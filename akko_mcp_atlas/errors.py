"""What an error means for an agent: the kind that says what to do about it.

Every error a tool answers is ``{"error": message, "kind": …}``. The message says what
happened in the server's own words, never in Atlas's: an answer of Atlas may quote what it
holds, an address or a stack trace. The kind is what an agent can act on:

* ``not_found``: Atlas holds no such entity, type, term, glossary or relationship, or the
  caller may not see it (Atlas does not always tell the two apart);
* ``permission``: Atlas or the identity provider refused the caller (``PermissionError``);
* ``invalid_argument``: the server refused the arguments before asking Atlas
  (``ValueError``), or Atlas refused the query (a DSL query it cannot parse);
* ``too_large``: Atlas answered more than the server reads for one request: narrow it;
* ``time_budget``: the call ran out of its time budget;
* ``busy`` when the server or a caller already runs as many calls as it may, and
  ``rate_limited`` when the caller or its application made more calls than the server's
  rate allows: try again after ``retry_after_seconds``, which both carry (the time until one
  more call passes for a rate limit, a short fixed pause for ``busy``);
* ``audit_unavailable`` when ``MCP_AUDIT_REQUIRED=true`` and the audit cannot be written;
* ``unavailable``: Atlas could not answer (no address answered, a 5xx, a page that is no
  JSON), which says nothing of what was asked;
* ``other``: the server failed in a way it did not foresee; its message names only the
  type of the failure, never its text (which may hold an address).

The audit is not affected: it keeps ``akko_mcp_atlas.audit.error_code``.
"""

from typing import Any

from .atlas.errors import AtlasAnswerTooLarge, AtlasError, AtlasNotFound, AtlasUnavailable

INVALID_ARGUMENT = "invalid_argument"
NOT_FOUND = "not_found"
TIME_BUDGET = "time_budget"
BUSY = "busy"
RATE_LIMITED = "rate_limited"
AUDIT_UNAVAILABLE = "audit_unavailable"
UNAVAILABLE = "unavailable"
TOO_LARGE = "too_large"
OTHER = "other"
PERMISSION = "permission"
# A message longer than this is no explanation.
MAX_ERROR_CHARS = 2000


def explain_error(exc: BaseException) -> dict:
    """``{"error", "kind"}`` for ``exc``; ``error`` is the exception's message, cut past
    `MAX_ERROR_CHARS` characters, and then says so."""
    if not isinstance(exc, (TimeoutError, PermissionError, AtlasError, OSError, ValueError)):
        return {"error": f"the call failed ({type(exc).__name__})", "kind": OTHER}
    message = str(exc) or type(exc).__name__
    if len(message) > MAX_ERROR_CHARS:
        message = message[:MAX_ERROR_CHARS] + "... (message cut)"
    out: dict[str, Any] = {"error": message}
    if isinstance(exc, TimeoutError):  # CallTimeout is one
        out["kind"] = TIME_BUDGET
    elif isinstance(exc, PermissionError):  # AtlasRefused is one
        out["kind"] = PERMISSION
    elif isinstance(exc, AtlasNotFound):
        out["kind"] = NOT_FOUND
    elif isinstance(exc, AtlasAnswerTooLarge):
        out["kind"] = TOO_LARGE
    elif isinstance(exc, (AtlasUnavailable, OSError)):
        out["kind"] = UNAVAILABLE
    elif isinstance(exc, ValueError):
        out["kind"] = INVALID_ARGUMENT
    else:
        out["kind"] = OTHER  # an AtlasError of no other kind
    return out
