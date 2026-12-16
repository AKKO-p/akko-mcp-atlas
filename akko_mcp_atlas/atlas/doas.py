"""Whether Atlas honours the server's ``doAs``: the check of the ``impersonation`` mode.

In the ``impersonation`` mode the server reaches Atlas with its own Kerberos account and asks
for each request to be served as the caller (``doAs=<caller>``). Atlas honours ``doAs`` only
on a request it authenticated with Kerberos, for a principal its proxy-user rule allows. When
something in between replaces the server's authentication (a Knox topology that authenticates
the server, then sends its own request to Atlas, with its own ``doAs`` or none), Atlas answers
every request, as the server's account or as Knox's user, never as the caller: Ranger then
grants each caller what that account may read, and nothing says so.

The check asks ``GET /api/atlas/admin/session`` with ``doAs=<ATLAS_IMPERSONATION_CHECK_USER>``
and reads the ``userName`` Atlas answers. The server starts only when it is that user. It runs
before the server serves, and in ``--check --strict``. Its messages name no user and no
address: the log says what to look at.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Optional

import httpx

from ..config import IMPERSONATION
from .client import AtlasClient, Credentials
from .errors import AtlasError, AtlasRefused
from .settings import AtlasSettings

PATH = "/admin/session"


class ImpersonationNotHonoured(Exception):
    """Atlas did not serve the check's ``doAs`` as the user it names."""


def short_name(name: str) -> str:
    """The user a principal or a name maps to by default: before any ``/`` and ``@``, lower
    case (``mcp-atlas/host@REALM`` is ``mcp-atlas``)."""
    return name.split("@", 1)[0].split("/", 1)[0].strip().lower()


async def check_impersonation(client: AtlasClient, user: str, principal: str = "") -> None:
    """Return when Atlas serves ``doAs=<user>`` as ``user``; raise `ImpersonationNotHonoured`
    saying what to look at otherwise."""
    try:
        doc = await client.get(PATH, credentials=Credentials(user=user, do_as=user))
    except AtlasRefused:
        raise ImpersonationNotHonoured(
            "Atlas refused the server's account acting as ATLAS_IMPERSONATION_CHECK_USER: "
            "check the proxy-user rule of the server's principal "
            "(atlas.proxyuser.<name>.hosts, .users, .groups), and that hosts holds the "
            "address Atlas sees the server's requests come from"
        ) from None
    except AtlasError as exc:
        raise ImpersonationNotHonoured(
            f"Atlas did not answer the impersonation check ({type(exc).__name__})"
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


def impersonation_problem(
    settings: AtlasSettings, transport: Optional[httpx.AsyncBaseTransport] = None
) -> str:
    """Empty when the ``impersonation`` mode is not set, or when Atlas honours the server's
    ``doAs``; else why not, as `check_impersonation` says it."""
    if settings.identity_mode != IMPERSONATION:
        return ""

    async def run() -> str:
        client = AtlasClient(settings, transport=transport)
        try:
            await check_impersonation(client, settings.check_user, settings.principal)
        except ImpersonationNotHonoured as exc:
            return str(exc)
        finally:
            await client.aclose()
        return ""

    return asyncio.run(run())
