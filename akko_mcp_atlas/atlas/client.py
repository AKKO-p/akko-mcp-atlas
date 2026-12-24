"""HTTP to Atlas: GET only, the addresses of ``ATLAS_URL`` in turn, as the caller.

The client sends nothing but ``GET``: no tool of this server can change Atlas, whatever
its arguments. It never reads the environment (``trust_env=False``: no implicit proxy, no
netrc), goes through ``ATLAS_PROXY`` only when it is set, and checks certificates against
``ATLAS_CA_BUNDLE`` when it is set. It sends ``X-XSRF-HEADER`` and a library ``User-Agent``
(Atlas's CSRF filter aims at browsers), and the call's request id as ``X-Request-Id``, the
one its audit line holds: a proxy in front of Atlas (Knox, an ingress, a service mesh) that logs
the header joins its own log to that line. It keeps no cookie: an Atlas session
(``ATLASSESSIONID``) names one user, and Atlas would serve the next caller as the user of
the session, whatever its token or its ``doAs``.

Each request is sent as the ``Credentials`` of its call (see `akko_mcp_atlas.atlas.identity`):
the caller's exchanged token (``Authorization: Bearer``), or the server's own account
(Basic, a Knox token, or Kerberos) with ``doAs=<caller>`` in the ``impersonation`` mode.
A path is built by the tools from validated segments, each percent-encoded
(``segment``); the query goes in ``params``, never in the path.

What an answer means:

- 401 or 403, or a redirect to an address outside ``ATLAS_URL`` (a Knox login on another
  host): ``AtlasRefused``, at once, with no other address tried, so that no loop of attempts
  locks an account. A 403 with ``ATLAS-403-00-001`` (Atlas refused the caller this object)
  is an ``AtlasRefused`` too, for this object;
- a 404 with an Atlas error code (``ATLAS-404-…``): ``AtlasNotFound``; a 400 with one
  (``ATLAS-400-…``): ``AtlasBadRequest``. A 404 or a 400 without one (a page, a wrong path
  behind Knox) is ``AtlasUnavailable``;
- a 500 with an Atlas error code (``ATLAS-500-…``), or with the text Atlas answers when it
  has no code for its failure (``AtlasFailed``): Atlas itself failed on this request (a
  query its graph could not run, say), and another address would run it again at the same cost:
  ``AtlasUnavailable`` with the code, and no other address is tried;
- a refused connection, a connection that does not open within
  ``ATLAS_CONNECT_TIMEOUT_SECONDS``, a request that could not be sent in time, a body that
  cannot be decoded or any other 5xx (a proxy's, a server starting): the next address is
  tried; when none answers, ``AtlasUnavailable``. A request sent and not answered in time is
  not sent again to another address (Atlas may still be running it: a costly query would run
  twice): it is ``AtlasUnavailable``, or the call's time budget when the call's budget cut its
  wait. An address that could not be connected to, or that did not answer in time, is left
  for the next one in the calls that follow, and logged once, by its position in
  ``ATLAS_URL``, until it answers again;
- a 200 that is not JSON (a Knox login page) or JSON that cannot be read:
  ``AtlasUnavailable``; a 204: ``None``;
- a body longer than ``ATLAS_MAX_RESPONSE_BYTES`` once decoded, or in a content coding
  other than none, ``identity``, ``gzip`` or ``deflate``: ``AtlasAnswerTooLarge``, for this
  request alone. Only the body of a 200, 400, 403 or 404 is read, and of a 500 in JSON.

A 401 to a request sent with the server's own account (Basic or a Knox token) holds the
account (`akko_mcp_atlas.atlas.account.AccountGuard`): its requests are refused without
being sent, so that a wrong password does not lock the account in the directory behind Atlas.

No request is retried on an answer: a 4xx is the answer. No message, log or exception
holds an address, a user, an answer's text or a secret; each ``AtlasUnavailable`` logs one
line, ``atlas unreachable``, word for word.

Every request waits within what is left of its call's budget (``time_allowed``), and at most
``ATLAS_MAX_CONCURRENT_REQUESTS`` requests are in flight in the process.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import zlib
from collections.abc import Awaitable, Callable, Generator, Mapping
from dataclasses import dataclass
from http.cookiejar import Cookie, CookieJar
from typing import Any
from urllib.parse import quote, unquote

import httpx

from .. import __version__
from ..audit import REQUEST_ID_HEADER, current_call, current_request_id, time_allowed
from .account import HELD, AccountGuard, proves_account
from .errors import (
    AtlasAnswerTooLarge,
    AtlasBadRequest,
    AtlasFailed,
    AtlasNotFound,
    AtlasRefused,
    AtlasUnavailable,
    KerberosRefused,
)
from .settings import BASIC, KERBEROS, KNOX, AtlasSettings
from .spnego import NegotiationError, SpnegoAuth

log = logging.getLogger(__name__)

USER_AGENT = f"akko-mcp-atlas/{__version__}"
API = "/api/atlas"
_MAX_REDIRECTS = 3
_REFUSED = (401, 403)
# Atlas's error codes, as ATLAS-404-00-005: anything else in an answer is not one, and
# never reaches the audit or the agent.
ATLAS_CODE = re.compile(r"ATLAS-\d{3}-\d{2}-[0-9A-Z]{3}")
# The answers whose body is read: a 200 holds the document, the others an Atlas error code.
_READ_BODY = frozenset({200, 400, 403, 404, 500})
# Atlas's code of a request it failed itself (ATLAS-500-00-001...): another address would run it
# again, at the same cost, to the same end.
_FAILED = "ATLAS-500-"
# How Atlas starts the body, sent as JSON, of a 500 it has no code for: a DSL query it parsed
# and could not run, for one.
_FAILED_TEXT = b"There was an error processing your request"
ACCEPT_ENCODING = "gzip, deflate"
# The most bytes decoded in one step of a compressed body.
_STEP = 65_536
TOO_LARGE = "atlas answered more than ATLAS_MAX_RESPONSE_BYTES for one request: narrow it"
UNREAD_CODING = "atlas answered in a content coding other than gzip or deflate"
# Atlas's answer when the caller may not read the object asked (UNAUTHORIZED_ACCESS).
OBJECTS_REFUSED = "ATLAS-403-00-001"


def segment(value: str) -> str:
    """``value`` as one segment of a path: every character but the unreserved ones encoded,
    ``/`` and ``.`` included, so that no value climbs out of the path it is put in."""
    text = quote(value, safe="")
    # quote leaves "." alone; ".." alone in a segment would climb one level.
    return text.replace(".", "%2E") if text.strip(".") == "" else text


@dataclass(frozen=True)
class Credentials:
    """How one call's requests authenticate: the caller's exchanged token (``bearer``), or
    the server's own account with ``do_as`` naming the caller, or the account alone;
    ``user`` is who Atlas sees, as the audit names it."""

    user: str = ""
    bearer: str = ""
    do_as: str = ""

    def __repr__(self) -> str:
        """Never the token."""
        return f"Credentials(user={self.user!r}, do_as={self.do_as!r})"


class _NoCookies(CookieJar):
    """A jar that keeps nothing: no session of one caller is ever sent for another."""

    def set_cookie(self, cookie: Cookie) -> None:  # noqa: D102 - CookieJar's contract
        return None

    def extract_cookies(self, response: Any, request: Any) -> None:  # noqa: D102
        return None


class _Outage(Exception):
    """This address could not answer; the next one may. ``connect`` says no connection
    could be opened to it."""

    def __init__(self, connect: bool = False) -> None:
        super().__init__("outage")
        self.connect = connect


class _TooLarge(Exception):
    """The body of an answer is longer than ``ATLAS_MAX_RESPONSE_BYTES``."""


class _Coding(Exception):
    """The body of an answer is in a content coding the client does not read."""


class _Identity:
    """No content coding: the bytes as they come; it ends where the body ends."""

    unconsumed_tail = unused_data = b""
    eof = True

    @staticmethod
    def decompress(data: bytes, max_length: int) -> bytes:
        return data


class _Deflate:
    """``deflate`` as servers send it: zlib-wrapped (RFC 9110), or raw as some send it."""

    def __init__(self) -> None:
        self._decoder: Any = None
        self._first = b""

    @property
    def unconsumed_tail(self) -> bytes:
        return self._decoder.unconsumed_tail if self._decoder is not None else b""

    @property
    def unused_data(self) -> bytes:
        return self._decoder.unused_data if self._decoder is not None else b""

    @property
    def eof(self) -> bool:
        return self._decoder is not None and self._decoder.eof

    def decompress(self, data: bytes, max_length: int) -> bytes:
        if self._decoder is None:
            # The first two bytes tell a zlib header (RFC 1950) from raw deflate data.
            self._first += data
            if len(self._first) < 2:
                return b""
            data, self._first = self._first, b""
            wrapped = (data[0] & 0x0F) == 8 and int.from_bytes(data[:2], "big") % 31 == 0
            self._decoder = zlib.decompressobj(zlib.MAX_WBITS if wrapped else -zlib.MAX_WBITS)
        return self._decoder.decompress(data, max_length)


def _decoder(response: httpx.Response) -> Any:
    """The decoder of the answer's ``Content-Encoding``: none, ``identity``, or exactly one
    of ``gzip`` and ``deflate``; any other coding, or more than one, raises ``_Coding``."""
    codings = [c.strip().lower() for c in response.headers.get("content-encoding", "").split(",")]
    codings = [c for c in codings if c and c != "identity"]
    if not codings:
        return _Identity()
    if codings == ["gzip"]:
        return zlib.decompressobj(16 + zlib.MAX_WBITS)
    if codings == ["deflate"]:
        return _Deflate()
    raise _Coding


class _AccountAuth(httpx.Auth):
    """The server's Basic account or Knox token, read again on each request so that a
    rotated file is followed."""

    def __init__(self, settings: AtlasSettings) -> None:
        self._settings = settings

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if self._settings.auth == BASIC:
            yield from httpx.BasicAuth(self._settings.user, self._settings.secret()).auth_flow(
                request
            )
            return
        request.headers["Authorization"] = f"Bearer {self._settings.secret()}"
        yield request


def client_options(settings: AtlasSettings) -> dict[str, Any]:
    """The keywords of the ``httpx.AsyncClient`` the server opens on the network."""
    return {
        "trust_env": False,
        "verify": settings.verify,
        "proxy": settings.proxy or None,
        "timeout": httpx.Timeout(
            settings.timeout_seconds, connect=settings.connect_timeout_seconds
        ),
        "follow_redirects": False,
        "cookies": _NoCookies(),
        "headers": {
            "X-XSRF-HEADER": "",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": ACCEPT_ENCODING,
        },
    }


def _error_code(response: httpx.Response, body: bytearray) -> str:
    """The ``errorCode`` of an Atlas error answer, or an empty string."""
    if not _is_json(response):
        return ""
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        return ""
    code = doc.get("errorCode") if isinstance(doc, dict) else None
    return code if isinstance(code, str) and ATLAS_CODE.fullmatch(code) else ""


def _climbs(url: httpx.URL) -> bool:
    """Whether the path of ``url``, decoded once or twice, has a ``.`` or ``..`` segment:
    ``join`` resolves the plain ones, never ``%2e%2e``, which the server may decode."""
    path = url.path  # decoded once by httpx
    return any(
        segment in (".", "..") for text in (path, unquote(path)) for segment in text.split("/")
    )


def _is_json(response: httpx.Response) -> bool:
    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
    return kind == "application/json" or kind.endswith("+json")


# What the client tells whoever counts its requests: the outcome and the seconds it took.
RequestObserver = Callable[[str, float], None]
# The seconds between two warnings that Atlas is unreachable: an outage is said, not each
# call it fails.
UNREACHABLE_LOG_SECONDS = 60.0


class AtlasClient:
    """Reads JSON from Atlas with GET, trying the addresses of ``ATLAS_URL`` in turn.

    ``transport`` replaces the network, its proxy included (tests); ``observe`` hears each
    request's outcome (``ok``, ``not_found``, ``bad_request``, ``refused``, ``too_large``,
    ``unavailable``) and its duration."""

    def __init__(
        self,
        settings: AtlasSettings,
        transport: httpx.AsyncBaseTransport | None = None,
        observe: RequestObserver | None = None,
        failover: Callable[[], None] | None = None,
        guard: AccountGuard | None = None,
    ) -> None:
        """Open the client; nothing is sent until the first ``get``. ``failover`` hears each
        request that another address of ``ATLAS_URL`` takes over. ``guard`` holds the
        requests of the server's account after Atlas refused it (`AccountGuard`)."""
        self._settings = settings
        self._urls = settings.urls
        self._first = 0
        self._observe = observe
        self._failover = failover or (lambda: None)
        # When "atlas unreachable" was last said, on the monotonic clock; None: never.
        self._warned_at: float | None = None
        self._unheard = 0
        # The addresses already said not to answer in time, until one answers again.
        self._said: set[int] = set()
        # The monotonic time of the last 2xx answer of an address, for /ready: a refusal or a
        # 4xx proves no more than an address that answers.
        self.answered_at: float | None = None
        self._slots: asyncio.Semaphore | None = None
        # Awaited before a request that acts as its caller: raises until Atlas has served the
        # check of the impersonation mode (`akko_mcp_atlas.atlas.doas.DoAsGate.ensure`).
        self.doas_ready: Callable[[], Awaitable[None]] | None = None
        self._kerberos = (
            SpnegoAuth(
                settings.principal,
                settings.keytab,
                settings.spn,
                workers=settings.max_concurrent_requests,
            )
            if settings.auth == KERBEROS
            else None
        )
        self._account = _AccountAuth(settings) if settings.auth in (BASIC, KNOX) else None
        self.guard = guard if self._account is not None else None
        options = client_options(settings)
        if transport is not None:
            options.pop("proxy")
        self._http = httpx.AsyncClient(transport=transport, **options)

    @property
    def settings(self) -> AtlasSettings:
        """The settings the client was opened with."""
        return self._settings

    async def get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        credentials: Credentials,
    ) -> Any:
        """The JSON Atlas answers for ``path`` (under ``/api/atlas``, its segments encoded by
        the caller with ``segment``), sent as ``credentials``; raises an ``AtlasError``.
        ``credentials`` has no default: a plugin that forgot it would read Atlas as the
        server's account (`akko_mcp_atlas.atlas.identity.CallIdentity` gives the call's)."""
        if credentials.do_as and self.doas_ready is not None:
            await self.doas_ready()
        if self._slots is None:
            self._slots = asyncio.Semaphore(self._settings.max_concurrent_requests)
        started = time.monotonic()
        outcome = "unavailable"
        try:
            async with self._slots:
                answer = await self._get(API + path, _params(params, credentials), credentials)
            outcome = "ok"
            return answer
        except AtlasNotFound:
            outcome = "not_found"
            raise
        except AtlasBadRequest:
            outcome = "bad_request"
            raise
        except AtlasRefused:
            outcome = "refused"
            raise
        except AtlasAnswerTooLarge:
            outcome = "too_large"
            raise
        finally:
            if self._observe is not None:
                self._observe(outcome, time.monotonic() - started)

    async def _get(self, path: str, params: list[tuple[str, str]], credentials: Credentials) -> Any:
        count, start = len(self._urls), self._first
        for step in range(count):
            index = (start + step) % count
            try:
                response, body = await self._send(
                    self._urls[index] + path, params, index, credentials
                )
            except _Outage as outage:
                if outage.connect:
                    # A silent or closed address is not tried first again.
                    self._first = (index + 1) % count
                if step + 1 < count:
                    self._failover()
                continue
            except _TooLarge:
                raise AtlasAnswerTooLarge(TOO_LARGE) from None
            except _Coding:
                raise AtlasAnswerTooLarge(UNREAD_CODING) from None
            # The address that answered, after a passive server's redirect included.
            self._first = self._index(response.url, index)
            return self._read(response, body)
        raise self._unavailable("no address of ATLAS_URL answered")

    async def _send(
        self,
        url: str,
        params: list[tuple[str, str]] | None,
        index: int,
        credentials: Credentials,
    ) -> tuple[httpx.Response, bytearray]:
        """One request to one address, following redirects among the addresses only."""
        for _ in range(_MAX_REDIRECTS + 1):
            at = self._index(httpx.URL(url), index)
            try:
                response, body = await self._fetch(url, params, credentials)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                self._late(at)
                raise _Outage(connect=True) from None
            except (httpx.WriteTimeout, httpx.PoolTimeout):
                # Not sent in time: another address may take it.
                self._late(at)
                raise _Outage(connect=True) from None
            except httpx.ReadTimeout:
                # Sent, then no answer in time: a frozen server, or a query that runs long.
                # The next calls start at another address; this one is not sent again.
                self._late(at)
                raise self._no_answer() from None
            except (httpx.TransportError, httpx.DecodingError):
                raise _Outage from None
            except NegotiationError as failed:
                # The same credentials fail on every address: none is tried.
                if failed.unreachable:
                    raise self._unavailable("the kerberos KDC could not be reached") from None
                raise KerberosRefused(
                    "the kerberos negotiation of the server's account was refused"
                ) from None
            self._said.discard(at)
            if response.status_code >= 500:
                code = _error_code(response, body) if response.status_code == 500 else ""
                if code.startswith(_FAILED):
                    raise self._unavailable(
                        f"atlas failed on the request ({code})", code, AtlasFailed
                    )
                if response.status_code == 500 and body.startswith(_FAILED_TEXT):
                    raise self._unavailable("atlas failed on the request", kind=AtlasFailed)
                raise _Outage
            if response.is_success:  # a refusal proves no more than an address that answers
                self.answered_at = time.monotonic()
            location = response.headers.get("location")
            # A redirect without a location is an answer like another: not followed.
            if not response.is_redirect or not location:
                return response, body
            target = response.url.join(location)
            if _climbs(target):
                # A "." or ".." the server decodes would leave the address's path behind
                # Knox: it is never followed, whatever it seems to stay under.
                raise AtlasRefused("atlas redirected to a path with a dot segment")
            if not self._ours(target):
                raise AtlasRefused("atlas redirected outside ATLAS_URL (a login page?)")
            # The redirect's location carries its own query; ours goes with it only when the
            # location has none (Atlas's passive server keeps the query in its redirect). The
            # caller's doAs always goes: a location without it would be served as the account.
            params = None if target.query else params
            if params is None and credentials.do_as:
                # Set in the location's own query, the caller's alone: a doAs the location
                # names for someone else is replaced.
                target = target.copy_set_param("doAs", credentials.do_as)
            url = str(target)
        raise _Outage

    async def _fetch(
        self, url: str, params: list[tuple[str, str]] | None, credentials: Credentials
    ) -> tuple[httpx.Response, bytearray]:
        """Send the request; with Kerberos, with a ``Negotiate`` token from the first send
        (Atlas would only challenge a request without one: one round trip saved on each
        request). A ``401`` that challenges a token sent is Atlas refusing it, never negotiated
        again (`_read`). The body of the answer is read only for the statuses whose body is
        read; any other is closed unread."""
        allowed = time_allowed(self._settings.timeout_seconds)
        timeout = httpx.Timeout(
            allowed, connect=min(allowed, self._settings.connect_timeout_seconds)
        )
        query = tuple(params) if params else None
        auth: httpx.Auth | None = None if credentials.bearer else self._account
        guard = self.guard if auth is not None else None
        if guard is not None and guard.held():
            raise AtlasRefused(HELD)  # never sent, nor counted: a held account is not tried
        request = self._http.build_request("GET", url, params=query, timeout=timeout)
        call = current_call()
        if call is not None:  # counted in its audit line, sent or not
            call.atlas_requests += 1
        request_id = current_request_id()
        if request_id:  # the edge's, checked by the door (a short token), or a fresh one
            request.headers[REQUEST_ID_HEADER] = request_id
        if credentials.bearer:
            request.headers["Authorization"] = f"Bearer {credentials.bearer}"
        if self._kerberos is not None:
            request = await self._kerberos.answer(request)
        response = await self._http.send(request, auth=auth, stream=True)
        if guard is not None:
            if response.status_code == 401:
                guard.refused(401)
            elif proves_account(response.status_code):
                guard.accepted()
        try:
            body = bytearray()
            status = response.status_code
            # A 500 is read only as JSON: a proxy's error page goes unread to the next address.
            if status in _READ_BODY and (status != 500 or _is_json(response)):
                body = await self._body(response)
            return response, body
        finally:
            await response.aclose()

    async def _body(self, response: httpx.Response) -> bytearray:
        """Read the body as it arrives and decode it in steps of at most 64 KiB, never more
        than the bytes left under ``ATLAS_MAX_RESPONSE_BYTES`` plus one: one byte more raises
        ``_TooLarge``, whatever ``Content-Length`` says. A coding the client does not read
        raises ``_Coding`` before anything is read. A compressed body that cannot be decoded,
        stops before its end or holds anything after it raises ``httpx.DecodingError``."""
        decoder = _decoder(response)
        cap, body = self._settings.max_response_bytes, bytearray()
        try:
            async for data in response.aiter_raw():
                while True:
                    step = min(cap - len(body) + 1, _STEP)
                    out = decoder.decompress(data, step)
                    body += out
                    if len(body) > cap:
                        raise _TooLarge
                    data = decoder.unconsumed_tail
                    # A full step may leave output in the decoder, even with no input left.
                    if not data and len(out) < step:
                        break
        except zlib.error:
            raise httpx.DecodingError("atlas answered a body that cannot be decoded") from None
        if not decoder.eof or decoder.unused_data:
            # Cut before its end, or more after it: the document may not be the one Atlas sent.
            raise httpx.DecodingError("atlas answered a body that does not end cleanly")
        return body

    def _late(self, index: int) -> None:
        """The address ``index`` did not answer in time: the next calls start after it when
        it is still the first and another address exists, and it is said once until it
        answers again."""
        count = len(self._urls)
        if count > 1 and self._first == index:
            self._first = (index + 1) % count
        if index not in self._said:
            self._said.add(index)
            log.warning(
                "atlas address %d of %d in ATLAS_URL did not answer in time", index + 1, count
            )

    def _ours(self, url: httpx.URL) -> bool:
        """Whether ``url`` lies under one of the addresses of ``ATLAS_URL``."""
        return self._index(url, -1) >= 0

    def _index(self, url: httpx.URL, default: int) -> int:
        """The index of the address of ``ATLAS_URL`` that ``url`` lies under, or ``default``."""
        for index, base in enumerate(self._urls):
            own = httpx.URL(base)
            if (url.scheme, url.host, url.port) == (own.scheme, own.host, own.port) and (
                url.path == own.path or url.path.startswith(own.path.rstrip("/") + "/")
            ):
                return index
        return default

    def _read(self, response: httpx.Response, body: bytearray) -> Any:
        status = response.status_code
        code = _error_code(response, body) if status in (400, 403, 404) else ""
        if status == 403 and code == OBJECTS_REFUSED:
            raise AtlasRefused("atlas refused the caller this object", code)
        if status in _REFUSED:
            raise AtlasRefused(f"atlas refused the request ({status})")
        if status == 404 and code.startswith("ATLAS-404-"):
            raise AtlasNotFound("atlas holds no such object, or the caller may not see it", code)
        if status == 400 and code.startswith("ATLAS-400-"):
            raise AtlasBadRequest(f"atlas refused the request as invalid ({code})", code)
        if status == 204:
            return None
        if status != 200:
            raise self._unavailable(f"atlas answered {status}")
        if not _is_json(response):
            raise self._unavailable("atlas answered a page that is not JSON")
        try:
            return json.loads(body)
        except (ValueError, RecursionError):  # nested past what Python reads
            raise self._unavailable("atlas answered JSON that cannot be read") from None

    def _no_answer(self) -> Exception:
        """A request sent and not answered in time: the call's time budget when the call's
        budget, not ``ATLAS_TIMEOUT_SECONDS``, cut the wait; else ``AtlasUnavailable``."""
        call = current_call()
        allowed = time_allowed(self._settings.timeout_seconds)
        if call is not None and allowed < self._settings.timeout_seconds:
            return call.timed_out()
        return self._unavailable("atlas did not answer in time")

    def _unavailable(
        self, why: str, code: str = "", kind: type[AtlasUnavailable] = AtlasUnavailable
    ) -> AtlasUnavailable:
        """``AtlasUnavailable``, said in the log once every ``UNREACHABLE_LOG_SECONDS``, with
        the failures not said since."""
        now = time.monotonic()
        if self._warned_at is None or now - self._warned_at >= UNREACHABLE_LOG_SECONDS:
            if self._unheard:
                log.warning("atlas unreachable (%d more since the last warning)", self._unheard)
            else:
                log.warning("atlas unreachable")
            self._warned_at, self._unheard = now, 0
        else:
            self._unheard += 1
        return kind(why, code)

    def close(self) -> None:
        """At the end of the process, out of its event loop: end the threads of Kerberos
        negotiations; the connections end with the process."""
        if self._kerberos is not None:
            self._kerberos.close()

    async def aclose(self) -> None:
        """Close the connections, and the threads of Kerberos negotiations."""
        await self._http.aclose()
        if self._kerberos is not None:
            self._kerberos.close()


def _params(params: Mapping[str, Any] | None, credentials: Credentials) -> list[tuple[str, str]]:
    """The query of a request: ``params`` in order (a list value repeats its key, None is
    left out, a boolean is ``true`` or ``false``), then ``doAs`` when the call impersonates."""
    out: list[tuple[str, str]] = []
    for key, value in (params or {}).items():
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            if item is None:
                continue
            out.append(
                (key, ("true" if item else "false") if isinstance(item, bool) else str(item))
            )
    if credentials.do_as:
        out.append(("doAs", credentials.do_as))
    return out
