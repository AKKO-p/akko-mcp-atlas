"""Stopping the work of a tool call when nobody waits for its answer any more.

A tool call's requests to Atlas are coroutines: the gate cancels the task that runs them
when the client leaves or the call runs out of its budget, and an awaited request ends at
once. The threads of the core (a token exchange, a Kerberos negotiation) are not stopped:
each is bounded by its own timeout (``ATLAS_TOKEN_EXCHANGE_TIMEOUT_SECONDS``,
``ATLAS_TIMEOUT_SECONDS``) and its result is dropped. Work a tool plugin runs outside the
event loop may register how to stop itself with ``watch``; ``cancel`` stops every one
registered, each in a short thread of its own, and any one registered afterwards is
stopped at once.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional


class Cancellation:
    """A signal that stops the work given it.

    Work registers how to stop itself while it runs (``watch``); ``cancel`` stops every one
    registered, each in a short thread of its own, side by side, and returns at once; any
    work registered afterwards is stopped at once. ``wait`` returns once every stop has
    ended."""

    def __init__(self) -> None:
        """A signal not yet given, with no work registered."""
        self._lock = threading.Lock()
        self._stops: list[Callable[[], None]] = []
        self._threads: list[threading.Thread] = []
        self._cancelled = False

    def is_set(self) -> bool:
        """Whether ``cancel`` was called."""
        return self._cancelled

    def watch(self, stop: Callable[[], None]) -> Callable[[], None]:
        """Call ``stop`` on ``cancel``, or now if it was called; returns what unregisters it."""
        with self._lock:
            if not self._cancelled:
                self._stops.append(stop)
                return lambda: self._forget(stop)
        stop()
        return lambda: None

    def _forget(self, stop: Callable[[], None]) -> None:
        with self._lock:
            if stop in self._stops:
                self._stops.remove(stop)

    def cancel(self) -> None:
        """Stop every work registered, and every one registered from now on, without
        waiting."""
        with self._lock:
            self._cancelled = True
            stops, self._stops = self._stops, []
        for stop in stops:
            thread = threading.Thread(target=stop, name="mcp-cancel", daemon=True)
            try:
                thread.start()
            except Exception:  # noqa: BLE001 - no thread to spare: stopped here, at once
                stop()
                continue
            self._threads.append(thread)

    def wait(self, timeout: Optional[float] = None) -> None:
        """Return once every stop ``cancel`` started has ended, or ``timeout`` seconds in
        all have passed when it is given."""
        end = None if timeout is None else time.monotonic() + timeout
        for thread in self._threads:
            thread.join(None if end is None else max(0.0, end - time.monotonic()))
