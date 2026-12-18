"""Whether Atlas honours the server's ``doAs``: the check of the ``impersonation`` mode.

In the ``impersonation`` mode the server reaches Atlas with its own Kerberos account and asks
for each request to be served as the caller (``doAs=<caller>``). Atlas honours ``doAs`` only
on a request it authenticated with Kerberos, for a principal its proxy-user rule allows. When
something in between replaces the server's authentication (a Knox topology that authenticates
the server, then sends its own request to Atlas, with its own ``doAs`` or none), Atlas answers
every request, as the server's account or as Knox's user, never as the caller: Ranger then
grants each caller what that account may read, and nothing says so.

The check asks ``GET /api/atlas/admin/session`` with ``doAs=<ATLAS_IMPERSONATION_CHECK_USER>``
and reads the ``userName`` Atlas answers. It runs before the server serves, and in
``--check --strict``. When Atlas answers as another user, or refuses the check, the server does
not start. When Atlas does not answer (a restart, an outage), the server starts not ready: the
readiness probe asks again (``atlas_doas_unchecked`` until then), and so does a call that
acts as its caller, refused and unsent until Atlas has served the check (`DoAsGate`). A
refusal seen then keeps ``/ready`` at ``atlas_doas_refused``. Its messages name no user and no
address: the log says what to look at.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Mapping
from typing import Optional

import httpx

from ..config import IMPERSONATION
from .client import AtlasClient, Credentials
from .errors import AtlasError, AtlasRefused, AtlasUnavailable, KerberosRefused
from .settings import AtlasSettings

log = logging.getLogger(__name__)

PATH = "/admin/session"
# The codes of /ready while the check has not passed.
UNCHECKED = "atlas_doas_unchecked"
REFUSED = "atlas_doas_refused"
# What a call that acts as its caller answers meanwhile: never a user or an address.
UNCHECKED_MESSAGE = (
    "atlas has not yet served the server's impersonation check: nothing is sent as a caller "
    "until it has (see /ready and the server's log)"
)
REFUSED_MESSAGE = (
    "atlas does not serve the server's doAs as the caller: nothing is sent as a caller "
    "(see the server's log)"
)


class ImpersonationNotHonoured(Exception):
    """Atlas answered the check, and did not serve its ``doAs`` as the user it names."""


class ImpersonationUnchecked(Exception):
    """Atlas did not answer the check: whether it honours ``doAs`` is not known yet."""


def short_name(name: str) -> str:
    """The user a principal or a name maps to by default: before any ``/`` and ``@``, lower
    case (``mcp-atlas/host@REALM`` is ``mcp-atlas``)."""
    return name.split("@", 1)[0].split("/", 1)[0].strip().lower()


async def check_impersonation(client: AtlasClient, user: str, principal: str = "") -> None:
    """Return when Atlas serves ``doAs=<user>`` as ``user``; raise `ImpersonationNotHonoured`
    saying what to look at otherwise, or `ImpersonationUnchecked` when Atlas did not answer."""
    try:
        doc = await client.get(PATH, credentials=Credentials(user=user, do_as=user))
    except KerberosRefused:
        raise ImpersonationNotHonoured(
            "the KDC refused the server's own Kerberos account, so Atlas was not asked: check "
            "ATLAS_PRINCIPAL and ATLAS_KEYTAB (the keytab must hold the principal's current "
            "keys) and the clocks, not the proxy-user rule"
        ) from None
    except AtlasRefused:
        raise ImpersonationNotHonoured(
            "Atlas refused the server's account acting as ATLAS_IMPERSONATION_CHECK_USER: "
            "check the proxy-user rule of the server's principal "
            "(atlas.proxyuser.<name>.hosts, .users, .groups), and that hosts holds the "
            "address Atlas sees the server's requests come from"
        ) from None
    except AtlasUnavailable as exc:
        raise ImpersonationUnchecked(
            f"Atlas did not answer the impersonation check ({type(exc).__name__})"
        ) from None
    except AtlasError as exc:
        raise ImpersonationNotHonoured(
            f"Atlas answered the impersonation check with an error ({type(exc).__name__})"
        ) from None
    served = doc.get("userName") if isinstance(doc, Mapping) else None
    if not isinstance(served, str) or not served.strip():
        raise ImpersonationNotHonoured(
            "Atlas answered the impersonation check without a user (admin/session)"
        )
    if short_name(served) == short_name(user):
        return
    whom = (
        "as the server's own account"
        if principal and short_name(served) == short_name(principal)
        else "as another user"
    )
    raise ImpersonationNotHonoured(
        f"Atlas served doAs=ATLAS_IMPERSONATION_CHECK_USER {whom}: the doAs does not reach "
        "Atlas, and every caller would read Atlas with that user's rights. A Knox topology "
        "replaces the server's doAs with its own: point ATLAS_URL at Atlas itself, or use the "
        "jwt mode through Knox"
    )


class DoAsGate:
    """Whether Atlas has served the check of the ``impersonation`` mode; passed at once in the
    other modes. Shared by the start, the readiness probe and the client of the tools: the
    first answer of Atlas is kept, a silence is asked again."""

    def __init__(
        self, settings: AtlasSettings, transport: Optional[httpx.AsyncBaseTransport] = None
    ) -> None:
        """A gate that has asked nothing yet; ``transport`` replaces the network (tests)."""
        self._settings, self._transport = settings, transport
        self._passed = settings.identity_mode != IMPERSONATION
        self._refused = ""
        self._lock = threading.Lock()

    def passed(self) -> bool:
        """Whether Atlas has served the check (always, out of the ``impersonation`` mode)."""
        return self._passed

    async def _ask(self) -> str:
        """Empty when Atlas honours the ``doAs``, else why not; `ImpersonationUnchecked` when
        Atlas did not answer. Keeps the answer."""
        client = AtlasClient(self._settings, transport=self._transport)
        try:
            await check_impersonation(client, self._settings.check_user, self._settings.principal)
        except ImpersonationNotHonoured as exc:
            log.error("atlas does not honour the server's doAs: %s", exc)
            self._refused = str(exc)
            return self._refused
        finally:
            await client.aclose()
        self._passed = True
        return ""

    def check(self) -> str:
        """Ask Atlas, out of any event loop, until it has answered: empty once it honours the
        ``doAs``, else why not. Raise `ImpersonationUnchecked` when Atlas did not answer."""
        with self._lock:
            if self._passed or self._refused:
                return self._refused
            return asyncio.run(self._ask())

    async def ensure(self) -> None:
        """In the loop of the tools, before a request that acts as its caller: return once
        Atlas has served the check, asking it first if need be; raise `AtlasUnavailable`
        otherwise, the request unsent."""
        if self._passed:
            return
        if not self._refused:
            try:
                if not await self._ask():
                    log.warning("atlas honours the server's doAs: the server serves")
                    return
            except ImpersonationUnchecked:
                raise AtlasUnavailable(UNCHECKED_MESSAGE) from None
        raise AtlasUnavailable(REFUSED_MESSAGE)

    def ping(self, ping: Callable[[float], None]) -> Callable[[float], None]:
        """``ping`` of the readiness probe, followed by the check until it has passed:
        `NotReady` ``atlas_doas_unchecked`` while Atlas does not answer it, and
        ``atlas_doas_refused`` once Atlas refused it."""
        from ..health import NotReady

        def checked(timeout: float) -> None:
            ping(timeout)
            if self._passed:
                return
            try:
                refused = self.check()
            except ImpersonationUnchecked as exc:
                raise NotReady(UNCHECKED, str(exc)) from None
            if refused:
                raise NotReady(REFUSED, refused)
            log.warning("atlas honours the server's doAs: the server serves")

        return checked


def impersonation_problem(
    settings: AtlasSettings, transport: Optional[httpx.AsyncBaseTransport] = None
) -> str:
    """Empty when the ``impersonation`` mode is not set, or when Atlas honours the server's
    ``doAs``; else why not, as `check_impersonation` says it, Atlas silent included."""
    try:
        return DoAsGate(settings, transport).check()
    except ImpersonationUnchecked as exc:
        return str(exc)
