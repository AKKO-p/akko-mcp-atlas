"""The HTTP client of Atlas: GET only, no cookie, the caller's credentials, bounded bodies,
failover across ``ATLAS_URL`` and errors that never name an address or a secret."""

import asyncio
import base64
import gzip
import json
import logging
import time
import zlib

import httpx
import pytest

from akko_mcp_atlas.atlas.client import (
    ACCEPT_ENCODING,
    TOO_LARGE,
    UNREAD_CODING,
    USER_AGENT,
    AtlasClient,
    Credentials,
    _Deflate,
    _Identity,
    _NoCookies,
    client_options,
    segment,
)
from akko_mcp_atlas.atlas.errors import (
    AtlasAnswerTooLarge,
    AtlasBadRequest,
    AtlasError,
    AtlasFailed,
    AtlasNotFound,
    AtlasRefused,
    AtlasUnavailable,
)
from akko_mcp_atlas.audit import CallTimeout, bind_call, reset_call
from tests.atlas_double import FakeAtlas, error
from tests.tool_doubles import settings

A = "https://atlas-a.example:21443"
B = "https://atlas-b.example:21443"
TWO = f"{A},{B}"
MIB = 1_048_576
PATH = "/v2/types/typedefs/headers"


class Chunks(httpx.AsyncByteStream):
    """A body sent in the chunks given; counts the bytes sent and whether it was closed."""

    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.sent = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.sent += len(chunk)
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


def streamed(response: httpx.Response) -> httpx.Response:
    """``response`` as the network gives it: its body not read yet."""
    if isinstance(response.stream, httpx.AsyncByteStream) and not isinstance(
        response.stream, httpx.ByteStream
    ):
        return response
    return httpx.Response(
        response.status_code, headers=response.headers, stream=httpx.ByteStream(response.content)
    )


def transport(handler) -> httpx.MockTransport:
    """A transport that answers with ``handler`` (sync or async), its bodies streamed; a
    transport (a `FakeAtlas`) as it is."""
    if isinstance(handler, httpx.MockTransport):
        return handler
    if asyncio.iscoroutinefunction(handler):

        async def wrapped(request):
            return streamed(await handler(request))

    else:

        def wrapped(request):
            return streamed(handler(request))

    return httpx.MockTransport(wrapped)


def build(handler, observe=None, **env) -> AtlasClient:
    """A client of the service account of the tests over ``handler``."""
    return AtlasClient(settings(**env), transport=transport(handler), observe=observe)


def run(client: AtlasClient, *calls):
    """Run ``(path, params, credentials)`` calls in turn on one loop, then close the client;
    each result is the answer or the error raised."""

    async def inner():
        results = []
        try:
            for path, params, credentials in calls:
                try:
                    results.append(await client.get(path, params, credentials=credentials))
                except Exception as exc:  # noqa: BLE001 - the test looks at the error
                    results.append(exc)
        finally:
            await client.aclose()
        return results

    return asyncio.run(inner())


def one(handler, path=PATH, params=None, credentials=Credentials(), observe=None, **env):
    """One call on a new client: its answer or its error."""
    (result,) = run(build(handler, observe, **env), (path, params, credentials))
    return result


def ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"host": request.url.host})


def assert_clean(exc: BaseException) -> None:
    """No address, user or secret in what the agent may read."""
    text = str(exc) + repr(exc)
    for secret in ("atlas-a", "atlas-b", "svc", "pw", "example"):
        assert secret not in text, text


# ---------------------------------------------------------------- paths and credentials


def test_segment_keeps_a_value_inside_its_path_segment():
    """No value climbs out of the segment it is put in."""
    assert segment("a/b?c#d") == "a%2Fb%3Fc%23d"
    assert segment("..") == "%2E%2E"
    assert segment(".") == "%2E"
    assert segment("a.b") == "a.b"
    assert segment("") == ""


def test_credentials_repr_never_shows_the_token():
    """The exchanged token never reaches a log through a repr."""
    text = repr(Credentials(user="alice", bearer="secret-token", do_as="alice"))
    assert "secret-token" not in text and "alice" in text


# ---------------------------------------------------------------- what is sent


def test_only_get_with_the_csrf_header_and_a_library_user_agent():
    """Every request is a GET with X-XSRF-HEADER, a library User-Agent, JSON and the codings
    the client reads; the service account goes as Basic."""
    fake = FakeAtlas()
    got = one(fake, "/v2/types/typedefs/headers")
    assert isinstance(got, list)
    request = fake.last()
    assert request.method == "GET"
    assert request.url.path == "/api/atlas/v2/types/typedefs/headers"
    assert request.headers["x-xsrf-header"] == ""
    assert request.headers["user-agent"] == USER_AGENT
    assert USER_AGENT.startswith("akko-mcp-atlas/")
    assert request.headers["accept"] == "application/json"
    assert request.headers["accept-encoding"] == ACCEPT_ENCODING
    assert request.headers["authorization"] == "Basic " + base64.b64encode(b"svc:pw").decode()


def test_the_query_goes_in_params_in_order_with_doas_last():
    """Lists repeat their key, None is dropped, booleans are true/false; doAs is added last
    and only for an impersonated call."""
    fake = FakeAtlas()
    params = {"typeName": ["a", "b"], "skip": None, "flag": True, "off": False, "n": 3}
    one(fake, PATH, params, Credentials(user="bob", do_as="bob"))
    assert list(fake.last().url.params.multi_items()) == [
        ("typeName", "a"),
        ("typeName", "b"),
        ("flag", "true"),
        ("off", "false"),
        ("n", "3"),
        ("doAs", "bob"),
    ]
    one(fake, PATH)
    assert fake.last().url.query == b""
    one(fake, PATH, None, Credentials(user="bob", do_as="bob"))
    assert list(fake.last().url.params.multi_items()) == [("doAs", "bob")]


def test_a_bearer_replaces_the_servers_account():
    """The caller's exchanged token is the only authorization sent: never the account."""
    fake = FakeAtlas()
    one(fake, PATH, None, Credentials(user="alice", bearer="exchanged"))
    assert fake.last().headers.get_list("authorization") == ["Bearer exchanged"]


def test_a_knox_token_is_sent_as_a_bearer(tmp_path):
    """Knox: the token, read again from its file on each request after a rotation."""
    path = tmp_path / "knox"
    path.write_text("tok-1")
    fake = FakeAtlas()
    client = build(fake, ATLAS_USER=None, ATLAS_PASSWORD=None, ATLAS_KNOX_TOKEN_FILE=str(path))

    async def inner():
        try:
            await client.get(PATH, credentials=Credentials())
            first = fake.last().headers["authorization"]
            path.write_text("tok-2, rotated")
            await client.get(PATH, credentials=Credentials())
            return first, fake.last().headers["authorization"]
        finally:
            await client.aclose()

    assert asyncio.run(inner()) == ("Bearer tok-1", "Bearer tok-2, rotated")


def test_the_jwt_mode_sends_no_account():
    """Without a bearer, the jwt mode sends no authorization of its own."""
    fake = FakeAtlas()
    client = AtlasClient(
        settings(ATLAS_IDENTITY_MODE="jwt", ATLAS_USER=None, ATLAS_PASSWORD=None),
        transport=fake,
    )
    run(client, (PATH, None, Credentials()))
    assert "authorization" not in fake.last().headers


def test_cookies_are_never_kept():
    """An Atlas session names one user: a cookie set by Atlas is never sent again, for
    this caller or the next."""
    seen: list[str] = []

    def handler(request):
        seen.append(request.headers.get("cookie", ""))
        return httpx.Response(
            200, json={}, headers={"set-cookie": "ATLASSESSIONID=s1; Path=/; HttpOnly"}
        )

    client = build(handler)
    run(client, (PATH, None, Credentials()), (PATH, None, Credentials()))
    assert seen == ["", ""]
    client._http.cookies.set("ATLASSESSIONID", "s2")
    assert len(client._http.cookies.jar) == 0


def test_the_jar_keeps_nothing():
    """The jar itself drops every cookie, set or extracted from an answer."""
    from http.cookiejar import Cookie

    jar = _NoCookies()
    cookie = Cookie(
        0,
        "ATLASSESSIONID",
        "s1",
        None,
        False,
        "atlas.example",
        True,
        False,
        "/",
        True,
        True,
        None,
        False,
        None,
        None,
        {},
    )
    jar.set_cookie(cookie)
    response = httpx.Response(200, headers={"set-cookie": "ATLASSESSIONID=s1; Path=/"})
    response.request = httpx.Request("GET", f"{A}/api/atlas")
    httpx.Cookies(jar).extract_cookies(response)
    assert len(jar) == 0


def test_client_options_hold_no_implicit_network_setting():
    """No environment proxy or netrc, no redirect followed, the proxy only when set."""
    s = settings()
    options = client_options(s)
    assert options["trust_env"] is False and options["follow_redirects"] is False
    assert options["proxy"] is None and options["verify"] is True
    assert options["timeout"].connect == s.connect_timeout_seconds
    assert options["timeout"].read == s.timeout_seconds
    proxied = settings(ATLAS_PROXY="http://proxy.example:3128")
    assert client_options(proxied)["proxy"] == "http://proxy.example:3128"
    client = AtlasClient(proxied)  # on the network: nothing is sent until the first get
    assert client.settings is proxied and client.answered_at is None
    client.close()
    asyncio.run(client.aclose())


def test_the_wait_is_bounded_by_the_calls_budget():
    """A request never waits past what is left of its call's budget."""
    timeouts = []

    def handler(request):
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, json={})

    client = build(handler, ATLAS_TIMEOUT_SECONDS="10", ATLAS_CONNECT_TIMEOUT_SECONDS="2")

    async def inner():
        call, token = bind_call("t", budget_seconds=0.5)
        try:
            await client.get(PATH, credentials=Credentials())
        finally:
            reset_call(token)
        await client.get(PATH, credentials=Credentials())
        await client.aclose()

    asyncio.run(inner())
    within, alone = timeouts
    assert within["read"] <= 0.5 and within["connect"] <= 0.5
    assert alone["read"] == 10 and alone["connect"] == 2


def test_a_call_past_its_deadline_sends_nothing():
    """Past the budget, no request leaves: the call's timeout is raised."""
    fake = FakeAtlas()
    outcomes = []
    client = build(fake, observe=lambda o, s: outcomes.append(o))

    async def inner():
        call, token = bind_call("t", budget_seconds=0.01)
        try:
            await asyncio.sleep(0.05)
            with pytest.raises(CallTimeout):
                await client.get(PATH, credentials=Credentials())
        finally:
            reset_call(token)
            await client.aclose()
        return call

    call = asyncio.run(inner())
    assert call.expired and fake.requests == [] and outcomes == ["unavailable"]


def test_requests_in_flight_are_bounded():
    """At most ATLAS_MAX_CONCURRENT_REQUESTS requests are in flight at once."""
    flight = {"now": 0, "most": 0}

    async def handler(request):
        flight["now"] += 1
        flight["most"] = max(flight["most"], flight["now"])
        await asyncio.sleep(0.02)
        flight["now"] -= 1
        return httpx.Response(200, json={})

    client = build(handler, ATLAS_MAX_CONCURRENT_REQUESTS="2")

    async def inner():
        try:
            return await asyncio.gather(
                *(client.get(PATH, credentials=Credentials()) for _ in range(6))
            )
        finally:
            await client.aclose()

    assert asyncio.run(inner()) == [{}] * 6
    assert flight["most"] == 2


# ---------------------------------------------------------------- answers


def test_answers_map_to_errors_and_outcomes(caplog):
    """Each answer is the error the tools tell, observed with its outcome; none names an
    address, and an outage logs ``atlas unreachable`` word for word."""
    routes = {
        "/ok": {"a": 1},
        "/none": httpx.Response(204),
        "/missing": error(404, "ATLAS-404-00-005"),
        "/bad": error(400, "ATLAS-400-00-014", "Invalid DSL"),
        "/object": error(403, "ATLAS-403-00-001"),
        "/forbidden": error(403, "ATLAS-403-00-002"),
        "/unauthorized": httpx.Response(401),
        "/page404": httpx.Response(404, text="<html>nginx</html>"),
        "/text400": httpx.Response(400, text="bad"),
        "/badjson404": httpx.Response(
            404, content=b"{not json", headers={"content-type": "application/json"}
        ),
        "/list404": httpx.Response(404, json=[1]),
        "/foreign404": httpx.Response(404, json={"errorCode": "E-404"}),
        "/nocode404": httpx.Response(404, json={"errorCode": 404}),
        "/login": httpx.Response(200, html="<form>login</form>"),
        "/garbled": httpx.Response(
            200, content=b"{oops", headers={"content-type": "application/json"}
        ),
        "/vendor": httpx.Response(
            200, content=b'{"v": 2}', headers={"content-type": "Application/Vnd.Atlas+JSON; q=1"}
        ),
        "/teapot": httpx.Response(418, json={"errorCode": "ATLAS-418-00-001"}),
        "/notfound400": httpx.Response(400, json={"errorCode": "ATLAS-404-00-005"}),
    }
    outcomes: list[str] = []
    client = build(FakeAtlas(routes), observe=lambda outcome, seconds: outcomes.append(outcome))
    with caplog.at_level(logging.WARNING):
        got = dict(zip(routes, run(client, *((p, None, Credentials()) for p in routes))))
    assert got["/ok"] == {"a": 1} and got["/none"] is None and got["/vendor"] == {"v": 2}
    assert isinstance(got["/missing"], AtlasNotFound)
    assert got["/missing"].atlas_code == "ATLAS-404-00-005"
    assert isinstance(got["/bad"], AtlasBadRequest) and isinstance(got["/bad"], ValueError)
    assert got["/bad"].atlas_code == "ATLAS-400-00-014" and "Invalid DSL" not in str(got["/bad"])
    assert isinstance(got["/object"], AtlasRefused)
    assert got["/object"].atlas_code == "ATLAS-403-00-001"
    assert isinstance(got["/forbidden"], AtlasRefused) and got["/forbidden"].atlas_code == ""
    assert isinstance(got["/forbidden"], PermissionError)
    assert isinstance(got["/unauthorized"], AtlasRefused)
    unavailable = (
        "/page404",
        "/text400",
        "/badjson404",
        "/list404",
        "/foreign404",
        "/nocode404",
        "/login",
        "/garbled",
        "/teapot",
        "/notfound400",
    )
    for path in unavailable:
        assert type(got[path]) is AtlasUnavailable, path
    for value in got.values():
        if isinstance(value, AtlasError):
            assert_clean(value)
    assert outcomes == [
        "ok",
        "ok",
        "not_found",
        "bad_request",
        "refused",
        "refused",
        "refused",
        *["unavailable"] * 8,
        "ok",
        "unavailable",
        "unavailable",
    ]
    # Said once while the outage lasts, not for each call it fails.
    assert [r.getMessage() for r in caplog.records] == ["atlas unreachable"]


def test_observe_hears_the_duration():
    """The observer hears each request's outcome and how long it took."""
    heard = []
    one(FakeAtlas(), observe=lambda outcome, seconds: heard.append((outcome, seconds)))
    ((outcome, seconds),) = heard
    assert outcome == "ok" and 0 <= seconds < 5


def test_answered_at_follows_the_last_answer():
    """``answered_at`` moves on each answer that serves, never on an outage nor a refusal or a
    4xx: an account Atlas refuses keeps no request answering as proof that Atlas is ready."""
    fake = FakeAtlas(
        {
            "/down": httpx.Response(503),
            "/refused": httpx.Response(401),
            "/admin/version": {"Version": "2.4.0"},
        }
    )
    client = build(fake)
    assert client.answered_at is None

    async def inner():
        try:
            with pytest.raises(AtlasUnavailable):
                await client.get("/down", credentials=Credentials())
            with pytest.raises(AtlasNotFound):
                await client.get("/nope", credentials=Credentials())
            with pytest.raises(PermissionError):
                await client.get("/refused", credentials=Credentials())
            assert client.answered_at is None
            before = time.monotonic()
            await client.get("/admin/version", credentials=Credentials())
            return before
        finally:
            await client.aclose()

    before = asyncio.run(inner())
    assert client.answered_at is not None and client.answered_at >= before


# ---------------------------------------------------------------- failover


def test_a_5xx_or_a_transport_error_tries_the_next_address():
    """An address that cannot answer gives way to the next; the one that answered is asked
    first next time."""
    hosts: list[str] = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "atlas-a.example":
            return httpx.Response(503, text="down")
        return ok(request)

    client = build(handler, ATLAS_URL=TWO)
    first, second = run(client, (PATH, None, Credentials()), (PATH, None, Credentials()))
    assert first == second == {"host": "atlas-b.example"}
    assert hosts == ["atlas-a.example", "atlas-b.example", "atlas-b.example"]

    def broken(request):
        if request.url.host == "atlas-a.example":
            raise httpx.RemoteProtocolError("reset", request=request)
        return ok(request)

    assert one(broken, ATLAS_URL=TWO) == {"host": "atlas-b.example"}


def test_a_request_atlas_failed_itself_is_not_sent_to_another_address():
    """A 500 with an Atlas code (ATLAS-500-...) is Atlas failing on this request: the other
    address would run it again, at the same cost, to the same end."""
    hosts: list[str] = []
    outcomes: list[str] = []

    def handler(request):
        hosts.append(request.url.host)
        return error(500, "ATLAS-500-00-001")

    got = one(handler, ATLAS_URL=TWO, observe=lambda outcome, seconds: outcomes.append(outcome))
    assert isinstance(got, AtlasUnavailable) and got.atlas_code == "ATLAS-500-00-001"
    assert str(got) == "atlas failed on the request (ATLAS-500-00-001)"
    assert hosts == ["atlas-a.example"] and outcomes == ["unavailable"]


def test_a_500_of_atlas_without_a_code_is_not_sent_to_another_address():
    """Atlas has no code for some failures (a DSL query it parsed and could not run): its own
    text, sent as JSON, is told from a proxy's page."""
    hosts: list[str] = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(
            500,
            content=b"There was an error processing your request. It has been logged (ID 1f).",
            headers={"content-type": "application/json;charset=utf-8"},
        )

    got = one(handler, ATLAS_URL=TWO)
    assert isinstance(got, AtlasFailed) and str(got) == "atlas failed on the request"
    assert hosts == ["atlas-a.example"]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, json={"errorCode": "not an atlas code"}),
        httpx.Response(500, json={"errorCode": "ATLAS-503-00-001"}),
        httpx.Response(500, text="<html>proxy error</html>"),
        httpx.Response(502, json={"errorCode": "ATLAS-500-00-001"}),
    ],
)
def test_any_other_5xx_still_gives_way_to_the_next_address(answer):
    hosts: list[str] = []

    def handler(request):
        hosts.append(request.url.host)
        return answer if request.url.host == "atlas-a.example" else ok(request)

    assert one(handler, ATLAS_URL=TWO) == {"host": "atlas-b.example"}
    assert hosts == ["atlas-a.example", "atlas-b.example"]


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.WriteTimeout,
        httpx.PoolTimeout,
    ],
)
def test_a_silent_address_is_left_and_said_once(caplog, failure):
    """An address that does not connect or answer in time is not tried first again, and is
    logged once, by its position only, until it answers again."""
    state = {"down": True}
    hosts: list[str] = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "atlas-a.example" and state["down"]:
            raise failure("silent", request=request)
        return ok(request)

    client = build(handler, ATLAS_URL=TWO)

    async def inner():
        try:
            await client.get(PATH, credentials=Credentials())  # a fails, b answers
            client._first = 0  # as if b had failed since: a is tried first again
            await client.get(PATH, credentials=Credentials())  # a fails again: not said again
            state["down"] = False
            client._first = 0
            await client.get(
                PATH, credentials=Credentials()
            )  # a answers: said again on its next failure
            state["down"] = True
            client._first = 0
            await client.get(PATH, credentials=Credentials())
        finally:
            await client.aclose()

    with caplog.at_level(logging.WARNING):
        asyncio.run(inner())
    said = [r.getMessage() for r in caplog.records]
    assert said == ["atlas address 1 of 2 in ATLAS_URL did not answer in time"] * 2
    assert "atlas-a" not in caplog.text
    assert hosts == [
        "atlas-a.example",
        "atlas-b.example",
        "atlas-a.example",
        "atlas-b.example",
        "atlas-a.example",
        "atlas-a.example",
        "atlas-b.example",
    ]


def test_a_single_silent_address_is_unavailable(caplog):
    """With one address, nothing to move to: unavailable, and said once, the outage too."""

    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    client = build(handler)
    with caplog.at_level(logging.WARNING):
        results = run(client, (PATH, None, Credentials()), (PATH, None, Credentials()))
    assert all(type(r) is AtlasUnavailable for r in results)
    assert_clean(results[0])
    assert [r.getMessage() for r in caplog.records] == [
        "atlas address 1 of 1 in ATLAS_URL did not answer in time",
        "atlas unreachable",
    ]
    assert client._first == 0


def test_a_late_address_that_is_not_first_does_not_move_the_start():
    """Only the address tried first is moved past: a later one failing leaves the start on
    the next after it."""
    hosts: list[str] = []
    third = "https://atlas-c.example:21443"

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "atlas-a.example":
            return httpx.Response(502)
        if request.url.host == "atlas-b.example":
            raise httpx.ConnectError("refused", request=request)
        return ok(request)

    client = build(handler, ATLAS_URL=f"{TWO},{third}")
    first, second = run(client, (PATH, None, Credentials()), (PATH, None, Credentials()))
    assert first == second == {"host": "atlas-c.example"}
    assert hosts == ["atlas-a.example", "atlas-b.example", "atlas-c.example", "atlas-c.example"]


def test_a_refusal_is_never_tried_on_another_address():
    """A 401 is the answer: no loop of attempts that would lock the account."""
    hosts: list[str] = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(401)

    assert isinstance(one(handler, ATLAS_URL=TWO), AtlasRefused)
    assert hosts == ["atlas-a.example"]


# ---------------------------------------------------------------- redirects


def test_a_redirect_among_the_addresses_is_followed_and_remembered():
    """Atlas's passive server redirects to the active one: followed, the query kept, and
    the active one asked first next time."""
    seen: list[httpx.URL] = []

    def handler(request):
        seen.append(request.url)
        if request.url.host == "atlas-a.example":
            target = request.url.copy_with(host="atlas-b.example", query=None)
            return httpx.Response(307, headers={"location": str(target)})
        return ok(request)

    client = build(handler, ATLAS_URL=TWO)
    first, second = run(
        client, (PATH, {"q": "x"}, Credentials()), (PATH, {"q": "y"}, Credentials())
    )
    assert first == second == {"host": "atlas-b.example"}
    assert [(u.host, u.query) for u in seen] == [
        ("atlas-a.example", b"q=x"),
        ("atlas-b.example", b"q=x"),
        ("atlas-b.example", b"q=y"),
    ]


def test_a_redirect_carrying_its_own_query_replaces_ours():
    """The location's query is the one sent; ours is not added to it."""
    seen: list[httpx.URL] = []

    def handler(request):
        seen.append(request.url)
        if request.url.host == "atlas-a.example":
            target = request.url.copy_with(host="atlas-b.example", query=b"q=x&doAs=bob")
            return httpx.Response(302, headers={"location": str(target)})
        return ok(request)

    one(handler, PATH, {"q": "x"}, Credentials(do_as="bob"), ATLAS_URL=TWO)
    assert seen[-1].query == b"q=x&doAs=bob"


@pytest.mark.parametrize(
    "location",
    [
        "https://login.example/knox?origin=x",
        "http://atlas-a.example:21443/api/atlas/v2",
        "https://atlas-a.example:8443/api/atlas/v2",
    ],
)
def test_a_redirect_outside_the_addresses_is_a_refusal(location):
    """A Knox login page on another host is never followed: the account is refused."""
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": location})

    got = one(handler, ATLAS_URL=TWO)
    assert isinstance(got, AtlasRefused) and len(seen) == 1
    assert "login.example" not in str(got) and "8443" not in str(got)


def test_a_redirect_must_stay_under_the_address_path():
    """Behind a gateway, the address's path bounds what is ours."""
    base = "https://knox.example:8443/gateway/default/atlas"

    def handler(request):
        if request.url.path.endswith("/start"):
            return httpx.Response(302, headers={"location": "/gateway/default/atlas/api/atlas/end"})
        if request.url.path.endswith("/end"):
            return httpx.Response(302, headers={"location": "/gateway/default/atlas"})
        if request.url.path == "/gateway/default/atlas":
            return httpx.Response(302, headers={"location": "/gateway/other/api/atlas/x"})
        return ok(request)

    assert isinstance(one(handler, "/start", ATLAS_URL=base), AtlasRefused)


@pytest.mark.parametrize(
    "location",
    [
        "/gateway/default/atlas/%2e%2e/%2e%2e/other/api/atlas/x",
        "/gateway/default/atlas/api/%2E%2E/x",
        "/gateway/default/atlas/api/%252e%252e/x",
        "/gateway/default/atlas/api/%2e/x",
    ],
)
def test_a_redirect_with_a_dot_segment_is_refused(location):
    """A ".." the server decodes would climb out of the address's path behind Knox, while the
    encoded path seems to stay under it: refused, and never sent."""
    base = "https://knox.example:8443/gateway/default/atlas"
    seen: list[str] = []

    def handler(request):
        seen.append(request.url.raw_path.decode())
        return httpx.Response(302, headers={"location": location})

    got = one(handler, ATLAS_URL=base)
    assert (
        isinstance(got, AtlasRefused)
        and str(got) == "atlas redirected to a path with a dot segment"
    )
    assert len(seen) == 1


def test_too_many_redirects_is_an_outage():
    """A redirect loop among the addresses ends, as an address that cannot answer."""
    count = []

    def handler(request):
        count.append(1)
        return httpx.Response(302, headers={"location": str(request.url)})

    assert type(one(handler)) is AtlasUnavailable
    assert len(count) == 4


def test_a_redirect_without_location_is_an_answer():
    """Nothing to follow: an answer that is no document."""
    assert type(one(lambda r: httpx.Response(302))) is AtlasUnavailable


# ---------------------------------------------------------------- bodies


def test_a_body_at_the_cap_is_read_and_one_byte_more_is_refused():
    """The cap holds whatever Content-Length says."""
    at_cap = b'"' + b"a" * (MIB - 2) + b'"'
    env = {"ATLAS_MAX_RESPONSE_BYTES": str(MIB)}
    json_type = {"content-type": "application/json"}

    def exact(request):
        return httpx.Response(200, headers=json_type, stream=Chunks(at_cap))

    assert one(exact, **env) == "a" * (MIB - 2)

    over = Chunks(at_cap[:-1], b'a"')

    def larger(request):
        return httpx.Response(200, headers={**json_type, "content-length": "10"}, stream=over)

    outcomes = []
    got = one(larger, observe=lambda o, s: outcomes.append(o), **env)
    assert isinstance(got, AtlasAnswerTooLarge) and str(got) == TOO_LARGE
    assert outcomes == ["too_large"] and over.closed


def test_a_compression_bomb_is_cut_at_the_cap():
    """A small gzip that decodes past the cap is refused, never decoded whole."""
    bomb = gzip.compress(b'"' + b"0" * (4 * MIB) + b'"')
    assert len(bomb) < MIB

    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "content-encoding": "gzip"},
            stream=Chunks(bomb),
        )

    got = one(handler, ATLAS_MAX_RESPONSE_BYTES=str(MIB))
    assert isinstance(got, AtlasAnswerTooLarge)


def _compressed(coding: str, data: bytes) -> bytes:
    if coding == "gzip":
        return gzip.compress(data)
    if coding == "deflate":
        return zlib.compress(data)
    raw = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return raw.compress(data) + raw.flush()


@pytest.mark.parametrize("coding", ["gzip", "deflate", "raw-deflate"])
def test_gzip_and_both_deflates_are_read(coding):
    """gzip, zlib-wrapped deflate and raw deflate decode to the same document, a body larger
    than one step and sent a byte at a time at first included."""
    doc = {"rows": ["x" * 100] * 2000}  # about 200 KiB decoded: several steps
    payload = _compressed(coding, json.dumps(doc).encode())
    header = "deflate" if coding.endswith("deflate") else coding

    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "content-encoding": f"Identity, {header}"},
            stream=Chunks(payload[:1], payload[1:2], payload[2:]),
        )

    assert one(handler) == doc


@pytest.mark.parametrize(
    ("coding", "payload"),
    [
        ("gzip", gzip.compress(b'{"a": 1}')[:-6]),  # cut before its end
        ("gzip", gzip.compress(b'{"a": 1}') + b"trailing"),  # more after it
        ("gzip", b"not gzip at all"),  # cannot be decoded
        ("deflate", b""),  # nothing at all
        ("deflate", b"x"),  # less than a header
    ],
)
def test_a_body_that_does_not_decode_cleanly_is_an_outage(coding, payload):
    """A document cut or padded may not be the one Atlas sent: the address is passed over."""
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "atlas-b.example":
            return ok(request)
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "content-encoding": coding},
            stream=Chunks(payload),
        )

    assert one(handler, ATLAS_URL=TWO) == {"host": "atlas-b.example"}
    assert type(one(handler)) is AtlasUnavailable


@pytest.mark.parametrize("coding", ["br", "gzip, gzip", "deflate, gzip", "compress"])
def test_a_coding_the_client_does_not_read_is_refused_unread(coding):
    """No other coding, nor a stack of them, is decoded; the body is never read."""
    body = Chunks(b"\x1f\x8b" + b"x" * 100)
    outcomes = []

    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "content-encoding": coding},
            stream=body,
        )

    got = one(handler, observe=lambda o, s: outcomes.append(o))
    assert isinstance(got, AtlasAnswerTooLarge) and str(got) == UNREAD_CODING
    assert body.sent == 0 and body.closed and outcomes == ["too_large"]


@pytest.mark.parametrize("status", [204, 302, 401, 500, 503])
def test_only_the_bodies_of_documents_and_atlas_errors_are_read(status):
    """A challenge, a redirect or a 5xx is closed unread, however large."""
    body = Chunks(b" " * (4 * MIB))

    def handler(request):
        return httpx.Response(status, stream=body)

    one(handler, ATLAS_MAX_RESPONSE_BYTES=str(MIB))
    assert body.sent == 0 and body.closed


def test_the_decoders_alone():
    """The identity decoder passes bytes through; deflate waits for its two header bytes."""
    assert _Identity.decompress(b"abc", 1) == b"abc"
    assert _Identity.eof and _Identity.unused_data == b"" == _Identity.unconsumed_tail
    deflate = _Deflate()
    assert (deflate.eof, deflate.unused_data, deflate.unconsumed_tail) == (False, b"", b"")
    payload = zlib.compress(b"hello") + b"extra"
    assert deflate.decompress(payload[:1], 100) == b""
    assert deflate.decompress(payload[1:], 100) == b"hello"
    assert deflate.eof and deflate.unused_data == b"extra"


# ---------------------------------------------------------------- closing


def test_close_and_aclose_without_kerberos():
    """Closing a client without Kerberos ends its connections and nothing else."""
    client = build(FakeAtlas())
    client.close()
    asyncio.run(client.aclose())
    assert client._http.is_closed


def test_a_request_sent_and_not_answered_in_time_is_not_sent_again(caplog):
    """A read timeout: Atlas may still run the request (a costly DSL query, a deep lineage),
    so it is not sent to another address; the call answers unavailable, and the next calls
    start at the other address."""
    hosts: list[str] = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "atlas-a.example":
            raise httpx.ReadTimeout("slow", request=request)
        return ok(request)

    client = build(handler, ATLAS_URL=TWO)

    async def inner():
        try:
            with pytest.raises(AtlasUnavailable, match="did not answer in time"):
                await client.get(PATH, credentials=Credentials())
            await client.get(PATH, credentials=Credentials())
        finally:
            await client.aclose()

    with caplog.at_level(logging.WARNING):
        asyncio.run(inner())
    assert hosts == ["atlas-a.example", "atlas-b.example"]


def test_a_read_timeout_the_calls_budget_cut_is_the_calls_time_budget():
    """When the call's budget, shorter than ATLAS_TIMEOUT_SECONDS, cut the wait, the call
    ran out of its time: CallTimeout, as the agent is told."""

    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    client = build(handler)

    async def inner():
        call, token = bind_call("get_entity", budget_seconds=5)
        try:
            with pytest.raises(CallTimeout):
                await client.get(PATH, credentials=Credentials())
            return call.expired
        finally:
            reset_call(token)
            await client.aclose()

    assert asyncio.run(inner())


# ---- the server's account held after Atlas refused it


def _guarded(handler, **env):
    from akko_mcp_atlas.atlas.account import AccountGuard

    guard = AccountGuard()
    client = AtlasClient(settings(**env), transport=transport(handler), guard=guard)
    return client, guard


def test_a_refused_account_is_not_sent_again_until_its_hold_ends():
    """A wrong password: the first request is refused by Atlas, the next ones by the server
    without being sent, so that the directory behind Atlas never locks the account."""
    from akko_mcp_atlas.atlas.account import HELD

    sent = []

    def refuse(request):
        sent.append(request)
        return httpx.Response(401)

    client, guard = _guarded(refuse)
    call = Credentials(user="svc")
    first, second, third = run(client, (PATH, None, call), (PATH, None, call), (PATH, None, call))
    assert isinstance(first, AtlasRefused) and "(401)" in str(first)
    assert isinstance(second, AtlasRefused) and str(second) == HELD
    assert isinstance(third, AtlasRefused) and len(sent) == 1
    assert guard.held() > 0


def test_a_held_request_is_not_counted_as_sent_in_the_audit_line():
    client, guard = _guarded(lambda request: httpx.Response(401))
    guard.refused(401)

    async def inner():
        call, token = bind_call("search_entities", budget_seconds=5)
        try:
            with pytest.raises(AtlasRefused):
                await client.get(PATH, credentials=Credentials())
        finally:
            reset_call(token)
            await client.aclose()
        return call.atlas_requests

    assert asyncio.run(inner()) == 0


def test_a_403_or_a_callers_token_never_holds_the_account():
    """A 403 is Atlas refusing an object or a doAs to an account it authenticated; a 401 to a
    caller's own token says nothing of the server's account."""
    sent = []

    def answer(request):
        sent.append(request)
        return httpx.Response(403 if "Basic" in request.headers.get("authorization", "") else 401)

    client, guard = _guarded(answer)
    results = run(
        client,
        (PATH, None, Credentials(user="svc")),
        (PATH, None, Credentials(user="alice", bearer="tok")),
        (PATH, None, Credentials(user="svc")),
    )
    assert all(isinstance(r, AtlasRefused) for r in results) and len(sent) == 3
    assert guard.held() == 0.0


def test_an_answer_served_releases_the_account():
    """When the hold ends, one request tries the account; served, it releases it."""
    from akko_mcp_atlas.atlas.account import AccountGuard

    now = [1000.0]
    guard = AccountGuard(clock=lambda: now[0])
    client = AtlasClient(
        settings(),
        transport=transport(lambda request: httpx.Response(200, json={"ok": 1})),
        guard=guard,
    )
    guard.refused(401)
    now[0] += 60.0
    assert run(client, (PATH, None, Credentials()), (PATH, None, Credentials())) == [
        {"ok": 1},
        {"ok": 1},
    ]
    assert guard.held() == 0.0


def test_kerberos_and_the_jwt_mode_have_no_account_to_hold():
    from akko_mcp_atlas.atlas.account import AccountGuard

    jwt = settings(ATLAS_IDENTITY_MODE="jwt", ATLAS_USER=None, ATLAS_PASSWORD=None)
    client = AtlasClient(
        jwt, transport=transport(lambda r: httpx.Response(401)), guard=AccountGuard()
    )
    assert client.guard is None
    asyncio.run(client.aclose())


@pytest.mark.parametrize("status", [403, 404, 400])
def test_a_trial_refused_an_object_still_releases_the_account(status):
    """A 403 or a 404 to the trial comes after Atlas authenticated the account: released, the
    next requests go at once instead of one per trial."""
    from akko_mcp_atlas.atlas.account import AccountGuard

    now = [1000.0]
    guard = AccountGuard(clock=lambda: now[0])
    client = AtlasClient(
        settings(), transport=transport(lambda request: httpx.Response(status)), guard=guard
    )
    guard.refused(401)
    now[0] += 60.0
    run(client, (PATH, None, Credentials()))
    assert guard.held() == 0.0


@pytest.mark.parametrize("status", [302, 407, 500, 503])
def test_a_redirect_a_proxy_refusal_or_a_5xx_proves_nothing(status):
    from akko_mcp_atlas.atlas.account import AccountGuard, proves_account

    assert not proves_account(status)
    now = [1000.0]
    guard = AccountGuard(clock=lambda: now[0])
    client = AtlasClient(
        settings(), transport=transport(lambda request: httpx.Response(status)), guard=guard
    )
    guard.refused(401)
    now[0] += 60.0
    run(client, (PATH, None, Credentials()))
    assert guard.held() > 0  # the trial's window: the others still wait
