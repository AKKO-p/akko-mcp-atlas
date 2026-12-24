"""The failures of a read of Atlas, as the tools tell them to an agent.

None of their messages holds an address, a user, a secret or a text Atlas answered: an
answer of Atlas may quote what it holds, and an error goes to the agent.
"""

from __future__ import annotations


class AtlasError(Exception):
    """A read of Atlas that failed; ``atlas_code`` is the error code Atlas gave, when any
    (``ATLAS-404-00-005``), which the audit keeps."""

    def __init__(self, message: str, atlas_code: str = "") -> None:
        """A failure said by ``message``, with Atlas's ``atlas_code`` when it gave one."""
        super().__init__(message)
        self.atlas_code = atlas_code


class AtlasRefused(AtlasError, PermissionError):
    """Atlas, Knox or the KDC refused the account the request was sent as (401 or 403, a
    Kerberos negotiation refused, a redirect to a login page)."""


class KerberosRefused(AtlasRefused):
    """The KDC refused the server's own Kerberos account (its principal or its keytab):
    nothing was sent to Atlas."""


class AtlasUnavailable(AtlasError):
    """No address of ``ATLAS_URL`` could answer, or one answered what is no answer (a 5xx,
    a page that is not JSON)."""


class AtlasFailed(AtlasUnavailable):
    """Atlas answered, and failed itself on this request (a 500 of its own): another address
    would fail the same way."""


class AtlasAnswerTooLarge(AtlasError):
    """Atlas answered more than ``ATLAS_MAX_RESPONSE_BYTES`` for one request, or in a
    content coding the client does not read."""


class AtlasNotFound(AtlasError, LookupError):
    """Atlas says that what was asked does not exist (or that the caller may not see it)."""


class AtlasBadRequest(AtlasError, ValueError):
    """Atlas refused the request itself: a DSL query it cannot parse, an attribute a type
    does not have, a value it does not take."""
