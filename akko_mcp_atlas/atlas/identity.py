"""Who Atlas sees for a tool call: the ``Credentials`` its requests are sent with.

``ATLAS_IDENTITY_MODE`` decides, once for the process:

- ``jwt`` (the default): the verified caller's own token is exchanged at the identity
  provider (RFC 8693, `akko_mcp_atlas.token_exchange`) for a token whose audience is
  Knox, which every request carries. The caller's token itself never reaches Atlas.
- ``impersonation``: the server's own Kerberos account, with ``doAs=<caller>``: Atlas
  serves the request as the caller under its ``atlas.proxyuser`` rule for the account. The
  name is the verified subject (``MCP_JWT_USER_CLAIM``), never a name an argument gives,
  and only a name Atlas and Hadoop take as a user (`USER_NAME`) is sent.
- ``service``, only when named: the server's one account, whoever calls.

A call with no verified caller in the first two modes is refused (``PermissionError``):
it would otherwise run as the server's account.
"""

from __future__ import annotations

import asyncio
import re
from typing import Optional

import httpx

from ..audit import note
from ..config import IMPERSONATION, JWT
from ..identity import current_bearer, current_subject
from ..token_exchange import TokenExchange
from .client import Credentials
from .errors import AtlasUnavailable
from .settings import AtlasSettings

# A user name Atlas, Ranger and Hadoop's proxy-user rules take: letters, digits, and
# . _ @ - (a Kerberos-style user@REALM included), 1 to 256 characters.
USER_NAME = re.compile(r"[A-Za-z0-9._@-]{1,256}")


class CallIdentity:
    """The credentials of the current call, by the process's identity mode.

    ``exchange`` (the ``jwt`` mode) is the token exchange; it is called in a thread, since
    it may wait on the identity provider."""

    def __init__(self, settings: AtlasSettings, exchange: Optional[TokenExchange] = None) -> None:
        """Hold the mode and, for ``jwt``, the exchange; raises ValueError when ``jwt`` has
        none."""
        self._settings = settings
        self._exchange = exchange
        if settings.identity_mode == JWT and exchange is None:
            raise ValueError("ATLAS_IDENTITY_MODE=jwt needs the token exchange")

    @property
    def mode(self) -> str:
        """The identity mode."""
        return self._settings.identity_mode

    async def credentials(self) -> Credentials:
        """The credentials of the current call, noted in its audit record (``atlas_user``);
        raises ``PermissionError`` when the mode needs a verified caller and there is none, or
        when the identity provider refuses the exchange, and ``AtlasUnavailable`` when it
        cannot be reached or does not answer in time."""
        mode = self._settings.identity_mode
        if mode == JWT:
            bearer, subject = current_bearer(), current_subject()
            if not bearer or not subject:
                raise PermissionError(
                    "this server reads Atlas as the verified caller and the request carries no "
                    "verified token"
                )
            assert self._exchange is not None
            try:
                token = await asyncio.to_thread(self._exchange.token_for, bearer)
            except httpx.TimeoutException:
                raise AtlasUnavailable(
                    "the identity provider did not answer the token exchange in time"
                ) from None
            except httpx.HTTPError:
                raise AtlasUnavailable(
                    "the identity provider could not be reached for the token exchange"
                ) from None
            credentials = Credentials(user=subject, bearer=token)
        elif mode == IMPERSONATION:
            subject = current_subject()
            if not subject:
                raise PermissionError(
                    "this server reads Atlas as the verified caller and the request carries no "
                    "verified token"
                )
            if not USER_NAME.fullmatch(subject):
                raise PermissionError(
                    "the caller's user name holds characters Atlas does not take in doAs; set "
                    "MCP_JWT_USER_CLAIM to a claim that holds the user name Atlas knows"
                )
            credentials = Credentials(user=subject, do_as=subject)
        else:
            credentials = Credentials(user=self._settings.account())
        note(atlas_user=credentials.user)
        return credentials
