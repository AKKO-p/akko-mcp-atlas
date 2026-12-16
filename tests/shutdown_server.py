"""The real server process, run by ``test_shutdown``, its Atlas client marked as it closes.

The server closes its Atlas client (``AtlasClient.close``) once, whichever path stops it.
Here that close appends ``closing`` to the file ``SHUTDOWN_MARKER`` names when it starts and
``closed`` when it ends, ``SHUTDOWN_CLOSE_SECONDS`` later, so the test sees whether, and how
often, a stop closed the client. ``SHUTDOWN_READY`` names a file written once the server is
about to serve over stdio. Atlas (``https://atlas.invalid``) is never reached.
"""

from __future__ import annotations

import os
import sys
import time

from akko_mcp_atlas import __main__ as entry
from akko_mcp_atlas.atlas.client import AtlasClient

_close = AtlasClient.close


def _marked_close(self: AtlasClient) -> None:
    with open(os.environ["SHUTDOWN_MARKER"], "a", encoding="utf-8") as out:
        out.write("closing\n")
    time.sleep(float(os.environ.get("SHUTDOWN_CLOSE_SECONDS", "0")))
    _close(self)
    with open(os.environ["SHUTDOWN_MARKER"], "a", encoding="utf-8") as out:
        out.write("closed\n")


AtlasClient.close = _marked_close  # type: ignore[method-assign]

_serve_stdio = entry.run_stdio


def _ready_then_serve(*args, **kwargs):
    with open(os.environ["SHUTDOWN_READY"], "w", encoding="utf-8") as out:
        out.write("ready\n")
    return _serve_stdio(*args, **kwargs)


entry.run_stdio = _ready_then_serve

if __name__ == "__main__":
    sys.argv = ["akko-mcp-atlas"]
    entry.main()
