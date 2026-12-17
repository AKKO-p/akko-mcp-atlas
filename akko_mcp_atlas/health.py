"""Kubernetes health endpoints: /health (process liveness) and /ready (Atlas reachable).

/health deliberately does NOT probe Atlas: a liveness check that depends on a downstream
would restart every pod the moment Atlas hiccups, turning a partial outage into a total one.
It answers 503 only when the event loop that serves the tools has stalled.

/ready asks ``GET /api/atlas/admin/status`` of each address of ``ATLAS_URL`` in turn
(`ping_atlas`), with the server's own account when it has a password or a Knox token, with
none otherwise. Atlas answers its state: ``ACTIVE`` is ready, ``PASSIVE`` (the standby of a
high-availability pair) sends the probe to the next address. With an account, an active address
is asked ``GET /api/atlas/admin/version`` too: the status answers without credentials on many
Atlas servers, the version does not, so a wrong password makes /ready ``atlas_auth_failed``.
A 401 holds the account (`akko_mcp_atlas.atlas.account.AccountGuard`): until the hold ends or
the secret's file changes, the probe sends nothing and answers ``atlas_auth_failed``. An
address that asks for credentials the server does not send (Knox in front of the ``jwt``
mode, a Kerberos challenge) is reachable, and taken as ready: the probe cannot do more
without a caller.

Nothing /ready does blocks the event loop /health answers on: the probe runs in a thread of
its own, bounded by ``MCP_READY_TIMEOUT_SECONDS``. A failure is kept
``MCP_READY_CACHE_SECONDS`` and a success ``MCP_READY_KEEP_SECONDS``, and a request Atlas
served (a 2xx) for a tool since (``answered_at`` of the client) is as good a proof as a probe. A
failed /ready answers a stable code (``READINESS_CODES``), never what Atlas said; the
exception goes to the server's log, once each time the result changes. The probes have their
own counter, by result (``mcp_atlas_ready_checks_total``).
"""

from __future__ import annotations

import asyncio
import logging
import ssl
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Optional

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .atlas.account import AccountGuard
from .atlas.client import USER_AGENT
from .atlas.settings import BASIC, KNOX, AtlasSettings
from .config import (
    DEFAULT_READY_CACHE_SECONDS,
    DEFAULT_READY_KEEP_SECONDS,
    DEFAULT_READY_TIMEOUT_SECONDS,
)

log = logging.getLogger(__name__)

READY = "ready"
# How long the event loop of the tools may go without a beat before /health answers 503.
STALL_SECONDS = 30.0
AUDIT_UNAVAILABLE = "audit_unavailable"
# Every code a failed /ready may answer, and the label of the probes' counter.
READINESS_CODES = (
    READY,
    AUDIT_UNAVAILABLE,
    "atlas_passive",
    "atlas_unavailable",
    "atlas_auth_failed",
    "atlas_tls_failed",
    "atlas_timeout",
    "atlas_unreachable",
    "atlas_error",
    "atlas_doas_unchecked",
    "atlas_doas_refused",
)


class NotReady(Exception):
    """Atlas answered, and not as a ready server: ``code`` says how."""

    def __init__(self, code: str, message: str) -> None:
        """A failure of code ``code``."""
        super().__init__(message)
        self.code = code


def readiness_code(exc: BaseException) -> str:
    """Why Atlas is not ready, in one of ``READINESS_CODES``."""
    if isinstance(exc, NotReady):
        return exc.code
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "atlas_timeout"
    cause: Optional[BaseException] = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLError):
            return "atlas_tls_failed"
        cause = cause.__cause__ or cause.__context__
    if isinstance(exc, (httpx.TransportError, OSError)):
        return "atlas_unreachable"
    return "atlas_error"


def ping_atlas(
    settings: AtlasSettings,
    timeout: float,
    transport: Optional[httpx.BaseTransport] = None,
    guard: Optional[AccountGuard] = None,
) -> None:
    """Return when an address of ``ATLAS_URL`` is an active Atlas that accepts the server's
    account, within ``timeout`` seconds a request; raise `NotReady` or the transport's error
    of the last address.

    ``admin/status`` answers without credentials on many Atlas servers: with an account
    (Basic or a Knox token), an active address is asked ``admin/version`` too, which needs
    one, so that a wrong password is seen. A 401 there holds the account (``guard``); while it
    is held, nothing is sent and the probe answers ``atlas_auth_failed``."""
    account = settings.auth in (BASIC, KNOX)
    if account and guard is not None and guard.held():
        raise NotReady("atlas_auth_failed", "atlas refused the account; it is held")
    auth: Optional[httpx.Auth] = None
    if settings.auth == BASIC:
        auth = httpx.BasicAuth(settings.user, settings.secret())
    failure: BaseException = NotReady("atlas_unreachable", "no address of ATLAS_URL answered")
    options: dict[str, Any] = {
        "trust_env": False,
        "verify": settings.verify,
        "timeout": timeout,
        "follow_redirects": False,
        "headers": {"User-Agent": USER_AGENT, "Accept": "application/json"},
    }
    if transport is not None:
        options["transport"] = transport
    elif settings.proxy:
        options["proxy"] = settings.proxy
    with httpx.Client(**options) as http:
        for url in settings.urls:
            headers = (
                {"Authorization": f"Bearer {settings.secret()}"} if settings.auth == KNOX else {}
            )
            try:
                response = http.get(url + "/api/atlas/admin/status", auth=auth, headers=headers)
                status = response.status_code
                if status == 200 and account and _active(response):
                    # The status may answer anyone: the version proves the account.
                    response = http.get(
                        url + "/api/atlas/admin/version", auth=auth, headers=headers
                    )
                    status = response.status_code
                    if status == 200:
                        if guard is not None:
                            guard.accepted()
                        return
            except httpx.HTTPError as exc:
                failure = exc
                continue
            if status in (401, 403):
                if not account:
                    return  # reachable; only a caller's credentials go further
                if guard is not None:
                    if status == 401:
                        guard.refused(status)
                    else:  # a 403: authenticated, refused the version
                        guard.accepted()
                raise NotReady("atlas_auth_failed", f"atlas refused the account ({status})")
            if status != 200:  # a 5xx, or a redirect, which is never followed
                failure = NotReady("atlas_unavailable", f"atlas answered {status}")
                continue
            if _active(response):  # without an account: with one, an active one has returned
                return
            failure = _not_active(response)
    raise failure


def _state(response: httpx.Response) -> Optional[str]:
    """The ``Status`` of an ``admin/status`` answer, or None when it holds none."""
    try:
        state = response.json().get("Status", "")
    except (ValueError, AttributeError):
        return None
    return str(state)


def _active(response: httpx.Response) -> bool:
    return _state(response) == "ACTIVE"


def _not_active(response: httpx.Response) -> NotReady:
    state = _state(response)
    if state is None:
        return NotReady("atlas_unavailable", "atlas answered no status")
    return NotReady("atlas_passive", f"atlas is {state[:20] or 'not active'}")


class LoopWatch:
    """Whether the event loop that serves the tools still runs. It beats once a second from its
    start to its end; before the one and after the other, nothing is asked of it."""

    def __init__(
        self, stall_seconds: float = STALL_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """No beat yet; the loop is stalled ``stall_seconds`` after its last one."""
        self._stall, self._clock = stall_seconds, clock
        self._last: Optional[float] = None

    def beat(self) -> None:
        """The loop runs now."""
        self._last = self._clock()

    def end(self) -> None:
        """The loop stops serving: nothing more is expected of it."""
        self._last = None

    def stalled(self) -> bool:
        """Whether the loop has not beaten for too long."""
        last = self._last
        return last is not None and self._clock() - last > self._stall


class ReadinessProbe:
    """Whether Atlas is ready, asked out of the event loop: one probe at a time in a thread of
    its own (``ping``, bounded by ``timeout``), waited for ``timeout`` seconds at
    most, a failure kept ``cache_seconds`` and a success ``keep_seconds`` (never less; nothing
    is kept when ``cache_seconds`` is 0). A request Atlas has answered since (``answered_at`` of
    the client) is as good a proof as a probe: a server in use sends none. A probe still running
    past ``timeout`` answers ``atlas_timeout``, and no other starts until it ends: an Atlas that
    never answers holds one thread, never more."""

    def __init__(
        self,
        ping: Callable[[float], None],
        timeout: float = DEFAULT_READY_TIMEOUT_SECONDS,
        cache_seconds: float = DEFAULT_READY_CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        keep_seconds: float = 0.0,
        client: Any = None,
    ) -> None:
        """Keep the probe and the bounds; nothing probes Atlas before ``check``. ``client``,
        when given, says when Atlas last answered a tool (``answered_at``)."""
        self._ping, self._client, self._timeout = ping, client, timeout
        self._cache, self._clock = cache_seconds, clock
        self._keep = max(cache_seconds, keep_seconds) if cache_seconds > 0 else 0.0
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcp-ready")
        # Reentrant: a probe that ended before its callback is added runs it here, at once.
        self._lock = threading.RLock()
        self._pending: Optional[Future] = None
        self._last: Optional[tuple[float, str, Optional[BaseException]]] = None

    def _probe(self) -> tuple[str, Optional[BaseException]]:
        try:
            self._ping(self._timeout)
        except Exception as exc:  # noqa: BLE001 - any failure is a reason not to be ready
            return readiness_code(exc), exc
        return READY, None

    def _ended(self, done: Future) -> None:
        code, exc = done.result()  # _probe raises nothing
        with self._lock:
            self._last = (self._clock(), code, exc)
            self._pending = None

    async def check(self) -> tuple[str, Optional[BaseException]]:
        """``ready``, or the code of the reason Atlas is not, with the exception behind it."""
        with self._lock:
            last = self._last
            answered = getattr(self._client, "answered_at", None)
            if answered is not None and (last is None or answered > last[0]):
                last = (answered, READY, None)
            if last is not None:
                kept = self._keep if last[1] == READY else self._cache
                if self._clock() - last[0] < kept:
                    return last[1], last[2]
            pending = self._pending
            if pending is None:
                pending = self._pending = self._thread.submit(self._probe)
                pending.add_done_callback(self._ended)
        if pending.done():
            return pending.result()
        try:
            return await asyncio.wait_for(
                asyncio.shield(asyncio.wrap_future(pending)), self._timeout
            )
        except asyncio.TimeoutError:
            late = TimeoutError(f"Atlas did not answer within {self._timeout:g} s")
            with self._lock:
                self._last = (self._clock(), "atlas_timeout", late)
            return "atlas_timeout", late


def build_health_app(
    ping: Callable[[float], None],
    metrics: Any = None,
    *,
    timeout: float = DEFAULT_READY_TIMEOUT_SECONDS,
    cache_seconds: float = DEFAULT_READY_CACHE_SECONDS,
    watch: Optional[LoopWatch] = None,
    audit_blocked: Optional[Callable[[], bool]] = None,
    keep_seconds: float = DEFAULT_READY_KEEP_SECONDS,
    client: Any = None,
) -> Starlette:
    """The health app: ``/health`` never touches Atlas and answers 503 when ``watch`` says the
    loop of the tools is stalled; ``/ready`` answers 503 ``audit_unavailable`` while
    ``audit_blocked`` says so (given with ``MCP_AUDIT_REQUIRED=true`` only); ``/ready`` checks Atlas
    (``ping``, by a `ReadinessProbe` of ``timeout``, ``cache_seconds`` and
    ``keep_seconds``) and answers a code when it is not ready, ``/metrics`` when metrics are given.
    """
    last = [READY]
    probe = ReadinessProbe(ping, timeout, cache_seconds, keep_seconds=keep_seconds, client=client)

    def observe(result: str, exc: BaseException | None = None) -> None:
        if metrics is not None:
            metrics.ready_checks.labels(result=result).inc()
        if result == last[0]:
            return
        if result == AUDIT_UNAVAILABLE:
            log.error("not ready: the audit cannot be written (MCP_AUDIT_REQUIRED=true)")
        elif exc is not None:
            log.warning("not ready: %s (%s: %s)", result, type(exc).__name__, exc)
        else:
            log.info("ready again after %s", last[0])
        last[0] = result

    async def health(_request):
        if watch is not None and watch.stalled():
            return JSONResponse({"status": "error", "reason": "stalled"}, status_code=503)
        return JSONResponse({"status": "ok"})

    async def ready(_request):
        if audit_blocked is not None and audit_blocked():
            code, exc = AUDIT_UNAVAILABLE, None
        else:
            code, exc = await probe.check()
        observe(code, exc)
        if code != READY:
            return JSONResponse({"status": "error", "reason": code}, status_code=503)
        return JSONResponse({"status": READY})

    routes = [Route("/health", health), Route("/ready", ready)]
    if metrics is not None:

        async def metrics_route(_request):
            body, content_type = metrics.render()
            return Response(body, media_type=content_type)

        routes.append(Route("/metrics", metrics_route))

    return Starlette(routes=routes)
