"""The server's start and stop on the audit: what ran, with which settings, and how it ended.

An auditor asks which configuration served a call. The audit answers with two lines a
process writes on ``mcp.audit``, around its calls:

* ``server_start`` (``seq`` 0), as the server is ready to serve: the package's version and
  the commit the image was built from (``build``), the versions of Python, of the MCP SDK and
  of httpx (the Atlas client), the transport, the identity mode, the door, the extensions,
  the tools exposed, the limits, how Atlas is read (``atlas``: its addresses by count, the
  authentication, how certificates are checked, the Trino catalogs mapped), and
  ``config_sha256``, the SHA-256 of a canonical form of the configuration;
* ``server_stop``, as it stops: why (``signal``, ``stdin_closed``, ``error``), after how long,
  how many tool calls it answered, and the ``seq`` of its last line before this one.

``config_sha256`` never hashes a secret: the digest of a weak password is cracked offline. In
the canonical form, every secret is ``set`` or ``unset``: changing a secret leaves the digest
as it was, changing a limit changes it. It covers the settings of the core (``Config``), not
the settings of the Atlas connection, summed up in ``atlas`` without an address or a secret.

The commit comes from the image: its build writes it in the package (``BUILD_FILE``), and
nothing at run time can change it. Outside an image, ``build`` is empty. The digest of the
image is not known inside the container: read it from the platform
(``status.containerStatuses[].imageID`` on Kubernetes).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import platform
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from . import __version__
from .atlas.settings import AtlasSettings
from .audit import SERVER_START, SERVER_STOP
from .config import Config, proxy_networks
from .extensions import extension_names

__all__ = [
    "SERVER_START",
    "SERVER_STOP",
    "atlas_fields",
    "build_commit",
    "config_digest",
    "start_fields",
    "stop_reason",
]
# Why a server stopped.
STOP_SIGNAL = "signal"
STOP_STDIN_CLOSED = "stdin_closed"
STOP_ERROR = "error"
# The settings whose value never reaches the digest, only whether they are set.
SECRET_SETTINGS = frozenset({"user_token", "token_exchange_client_secret"})
# The file the image's build writes the commit to, beside the package's modules.
BUILD_FILE = Path(__file__).with_name("BUILD")
# The longest commit a line keeps: a full SHA-256 commit id.
BUILD_CHARS = 64


def build_commit(path: Path = BUILD_FILE) -> str:
    """The commit the image was built from, as its build wrote it: hexadecimal only, at most
    ``BUILD_CHARS`` characters; empty outside an image or for anything else."""
    try:
        text = path.read_text(encoding="ascii").strip().lower()
    except (OSError, UnicodeDecodeError):
        return ""
    if len(text) > BUILD_CHARS or not all(c in "0123456789abcdef" for c in text):
        return ""
    return text


def canonical(config: Config) -> dict[str, Any]:
    """The configuration as its digest reads it: every field by name, sorted, each secret
    ``set`` or ``unset``."""
    form: dict[str, Any] = {}
    for item in dataclasses.fields(config):
        value = getattr(config, item.name)
        if item.name in SECRET_SETTINGS:
            value = "set" if value else "unset"
        form[item.name] = value
    return dict(sorted(form.items()))


def config_digest(config: Config) -> str:
    """The SHA-256 of the canonical form of ``config``, in hexadecimal."""
    text = json.dumps(canonical(config), separators=(",", ":"), sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _version_of(package: str) -> str:
    try:
        return version(package)
    except PackageNotFoundError:
        return ""


def atlas_fields(settings: AtlasSettings) -> dict[str, Any]:
    """How the server reads Atlas, for the ``server_start`` line: the number of addresses,
    whether every one is https, the authentication of the server's own requests, how
    certificates are checked (``system`` or ``ca``), the Trino catalogs mapped and the
    table types; never an address, a user or a secret."""
    return {
        "addresses": len(settings.urls),
        "https": all(url.startswith("https://") for url in settings.urls),
        "auth": settings.auth,
        "tls_verify": "system" if settings.verify is True else "ca",
        "trino_catalogs": sorted(settings.clusters),
        "table_types": list(settings.table_types),
        "max_response_bytes": settings.max_response_bytes,
    }


def _proxies(value: str) -> int:
    try:
        return len(proxy_networks(value))
    except ValueError:
        return 0


def stop_reason(transport: str, exc: BaseException | None) -> str:
    """Why a server stopped, from how its serving ended: ``exc`` None is the end of stdin over
    stdio, a signal over HTTP (the transport returns once a signal shut it down); an
    interruption or an exit asked for is a signal; any other exception is an error."""
    if exc is None:
        return STOP_STDIN_CLOSED if transport == "stdio" else STOP_SIGNAL
    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
        return STOP_SIGNAL
    return STOP_ERROR


def start_fields(
    config: Config, tools: Iterable[str], atlas: Optional[Mapping[str, Any]] = None
) -> dict[str, Any]:
    """The fields of the ``server_start`` line of a server configured by ``config`` that
    exposes ``tools`` and reads ``atlas`` (`atlas_fields`); never a secret, never a value
    read."""
    return {
        "version": __version__,
        "build": build_commit(),
        "python": platform.python_version(),
        "mcp_sdk": _version_of("mcp"),
        "atlas_client": _version_of("httpx"),
        "identity_mode": config.identity_mode,
        "auth_required": config.auth_required,
        "audit_required": config.audit_required,
        "trusted_proxies": _proxies(config.trusted_proxies),
        "extensions": extension_names(config.extensions),
        "tools": list(tools),
        "limits": {
            "max_result_bytes": config.max_result_bytes,
            "search_max_limit": config.search_max_limit,
            "lineage_max_depth": config.lineage_max_depth,
            "call_timeout_s": config.call_timeout_seconds,
            "max_concurrent_calls": config.max_concurrent_calls,
            "rate_limit_caller": config.rate_limit_caller_per_minute,
            "rate_limit_client": config.rate_limit_client_per_minute,
        },
        "atlas": dict(atlas or {}),
        "otel": config.otel,
        "config_sha256": config_digest(config),
    }
