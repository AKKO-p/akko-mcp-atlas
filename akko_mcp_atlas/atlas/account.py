"""The server's own Atlas account held back after Atlas refused it.

A wrong password, or an expired Knox token, is refused by Atlas on every request. Sent again
and again, by the readiness probe every few seconds and by each tool call, it would lock the
account in the directory behind Atlas (an LDAP or Active Directory lockout policy counts the
failed binds), and the fault would outlive its fix. After a ``401`` to a request sent with
the account (Basic or a Knox token), `AccountGuard` holds every request of the account,
without sending it: 60 seconds the first time, then twice as long after each new refusal, up
to 15 minutes. When the hold ends, one request goes alone (a trial, of
``ATLAS_TIMEOUT_SECONDS`` at most); the others wait until it is answered. Any answer that
proves the account was authenticated releases it at once (`proves_account`: a 2xx, or a 4xx
other than 401 and 407, such as a 403 or a 404 to the trial), and so does a change of the
secret's file (``ATLAS_PASSWORD_FILE``, ``ATLAS_KNOX_TOKEN_FILE``): a rotated secret is tried
at once.

A ``403`` does not hold the account: Atlas authenticated it, and refuses one object, or a
caller of ``doAs``. Kerberos does not go through the guard: a refused negotiation fails on
the server's side, without a bind to count.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

# The first hold after a refusal, and the longest, in seconds.
FIRST_HOLD_SECONDS = 60.0
MOST_HOLD_SECONDS = 900.0
HELD = (
    "atlas refused the server's account: nothing is sent with it until the hold ends or "
    "its secret changes (see the server's log)"
)


def proves_account(status: int) -> bool:
    """Whether an answer of ``status`` to a request of the account proves that Atlas, or Knox
    before it, authenticated the account: a 2xx, or a 4xx other than a refusal of the
    credentials (401, or 407 from a proxy). A redirect (a login page) or a 5xx proves
    nothing."""
    return 200 <= status < 300 or (400 <= status < 500 and status not in (401, 407))


class AccountGuard:
    """Whether a request may be sent with the server's account now; shared by the client of
    the tools and the readiness probe, from any thread."""

    def __init__(
        self,
        stamp: Callable[[], str] = lambda: "",
        *,
        trial_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        observe: Callable[[float], None] | None = None,
    ) -> None:
        """A guard that holds nothing yet. ``stamp`` changes with the secret's file;
        ``observe`` hears 1 when the account is held and 0 when it is released."""
        self._stamp, self._trial, self._clock = stamp, trial_seconds, clock
        self._observe = observe or (lambda _value: None)
        self._lock = threading.Lock()
        self._holds = 0  # refusals in a row
        self._until = 0.0  # held until then, on the clock
        self._seen = ""  # the stamp of the secret refused
        self._trying = False  # the hold has ended and one request went to try the account

    def held(self) -> float:
        """The seconds the account is still held, or 0 when this request may go. When a hold
        has ended, the first caller gets 0 and the others wait for its answer (at most
        ``trial_seconds``)."""
        with self._lock:
            if not self._holds:
                return 0.0
            if self._stamp() != self._seen:
                self._release("the secret file changed: the server's account is tried again")
                return 0.0
            left = self._until - self._clock()
            if left > 0:
                return left
            # This one goes; the others wait for its answer, or the end of its trial.
            self._until, self._trying = self._clock() + self._trial, True
            return 0.0

    def refused(self, status: int) -> None:
        """Atlas answered ``status`` (401) to a request of the account: hold it, twice as
        long as the hold before, up to ``MOST_HOLD_SECONDS``. A refusal of a request sent
        before the hold began changes nothing."""
        with self._lock:
            now = self._clock()
            if self._holds and not self._trying and now < self._until:
                return  # sent before the hold began: refused like the one that began it
            self._holds += 1
            self._trying = False
            hold = min(FIRST_HOLD_SECONDS * 2 ** (self._holds - 1), MOST_HOLD_SECONDS)
            self._until, self._seen = now + hold, self._stamp()
            log.error(
                "atlas refused the server's account (%d): check ATLAS_USER and its password, "
                "or the Knox token; nothing is sent with it for %g s, or until its secret "
                "file changes",
                status,
                hold,
            )
            self._observe(1.0)

    def accepted(self) -> None:
        """Atlas authenticated a request of the account (`proves_account`): it is no longer
        held."""
        with self._lock:
            if self._holds:
                self._release("atlas accepts the server's account again")

    def _release(self, why: str) -> None:
        self._holds, self._until, self._seen, self._trying = 0, 0.0, "", False
        log.warning(why)
        self._observe(0.0)
