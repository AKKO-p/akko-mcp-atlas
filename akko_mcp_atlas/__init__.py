"""akko-mcp-atlas: a read-only MCP server for Apache Atlas.

Nineteen tools in seven toolsets, every request a GET, every request sent as the
verified caller (with a token for Atlas obtained by token exchange, or
impersonated by the server's own Kerberos account) or, when named, as one
configured identity; Atlas and its policy engine (Ranger) decide what that
identity may read.
"""

import os as _os

from .otel import drop_missing_tracer_provider as _drop_missing_tracer_provider

__version__ = "0.2.0"

# Before anything imports the MCP SDK, whose first import loads the tracer provider that
# OTEL_PYTHON_TRACER_PROVIDER names, and fails when none is installed (see `otel`).
OTEL_DROPPED = _drop_missing_tracer_provider(_os.environ)
