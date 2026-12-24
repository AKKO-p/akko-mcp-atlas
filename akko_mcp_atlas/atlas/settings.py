"""The settings of the connection to Atlas, read from the environment and checked once.

Every check raises ``ValueError``, so the server refuses to start; no message names an
address, a proxy or a secret. What a mode of ``ATLAS_IDENTITY_MODE`` takes:

- ``jwt``: no account of its own. Each request carries the token the identity provider
  exchanged for the caller (``Authorization: Bearer``), so every address of ``ATLAS_URL``
  must be https; a password, a Knox token or a keytab is refused, so that none is held
  for nothing.
- ``impersonation``: the server's Kerberos account (``ATLAS_AUTH=kerberos``, its principal
  and keytab), and ``doAs=<caller>`` on each request. https only: over plain http anyone on
  the path could change the ``doAs`` of a request the server authenticated.
- ``service``: one account, ``ATLAS_AUTH`` ``basic`` (``ATLAS_USER``, ``ATLAS_PASSWORD``),
  ``knox`` (``ATLAS_KNOX_TOKEN``) or ``kerberos``. A password or a Knox token is refused
  over plain http; Kerberos over http starts, with a warning.

http to a loopback address (``localhost``, ``127.0.0.0/8``, ``::1``) never leaves the host
and is taken as https is: a sidecar, a forwarded port, a local Atlas.

A secret may come from a file (``ATLAS_PASSWORD_FILE``, ``ATLAS_KNOX_TOKEN_FILE``), read
again when it is rotated.
"""

import hashlib
import ipaddress
import json
import os
import re
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from urllib.parse import urlsplit

from ..config import IMPERSONATION, JWT, SERVICE
from .secrets import FileSecret, secret_setting
from .spnego import load_spnego

NONE, BASIC, KNOX, KERBEROS = "none", "basic", "knox", "kerberos"
# Settings of Basic and Knox, refused with Kerberos so that none is silently ignored.
_BASIC_SETTINGS = (
    "ATLAS_USER",
    "ATLAS_PASSWORD",
    "ATLAS_PASSWORD_FILE",
    "ATLAS_KNOX_TOKEN",
    "ATLAS_KNOX_TOKEN_FILE",
)
_KERBEROS_SETTINGS = ("ATLAS_PRINCIPAL", "ATLAS_KEYTAB", "ATLAS_SPN")
# The entity types of a table, under which describe_catalog_table looks a Trino name up.
DEFAULT_TABLE_TYPES = ("hive_table", "iceberg_table")
# An Atlas type name, as the tools check them.
TYPE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,254}")
# The most types of ATLAS_TABLE_TYPES: describe_catalog_table asks Atlas once for each.
MAX_TABLE_TYPES = 8
# A user name Atlas, Ranger and Hadoop's proxy-user rules take: letters, digits, and
# . _ @ - (a Kerberos-style user@REALM included), 1 to 256 characters.
USER_NAME = re.compile(r"[A-Za-z0-9._@-]{1,256}")
DEFAULT_TIMEOUT_SECONDS = 10.0
# Well under a call's budget, so that a silent address gives way to the next one in time.
DEFAULT_CONNECT_TIMEOUT_SECONDS = 2.0
DEFAULT_MAX_CONCURRENT_REQUESTS = 16
MAX_CONCURRENT_REQUESTS = 256
# The longest body of one answer, once decoded: 16 MiB, and never under 1 MiB.
# A body's bytes are held while it is read and parsed (its JSON takes several times more):
# ATLAS_MAX_CONCURRENT_REQUESTS bodies of this size at most are held at once.
DEFAULT_MAX_RESPONSE_BYTES = 4_194_304
MAX_RESPONSE_BYTES = 67_108_864
MIN_RESPONSE_BYTES = 1_048_576


@dataclass(frozen=True)
class AtlasSettings:
    """The connection's settings, as ``read_settings`` validated them.

    ``auth`` is how the server authenticates its own requests: ``none`` in the ``jwt``
    mode (the caller's exchanged token goes with each request), ``kerberos`` in the
    ``impersonation`` mode, and the account of the ``service`` mode. ``clusters`` maps a
    Trino catalog, folded to lower case, to its Atlas cluster (empty: no Trino name is
    resolved).
    """

    urls: tuple[str, ...]
    identity_mode: str = JWT
    auth: str = NONE
    user: str = ""
    principal: str = ""
    keytab: str = field(default="", repr=False)
    spn: str = ""
    clusters: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    table_types: tuple[str, ...] = DEFAULT_TABLE_TYPES
    catalog_table_types: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS
    max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    # The user the impersonation check asks Atlas to serve (ATLAS_IMPERSONATION_CHECK_USER).
    check_user: str = ""
    verify: ssl.SSLContext | bool = field(default=True, repr=False, compare=False)
    # The SHA-256 of the file of ATLAS_CA_BUNDLE, empty without one: what the digest of the
    # configuration reads of the certificates trusted.
    ca_sha256: str = ""
    proxy: str = field(default="", repr=False)
    _secret: FileSecret | str = field(default="", repr=False)

    def warnings(self) -> list[str]:
        """What these settings leave open, said at start and in ``--check``."""
        if self.auth == KERBEROS and any(_plain(url, bool(self.proxy)) for url in self.urls):
            return [
                "ATLAS_URL has an http address: Kerberos authenticates the account, "
                "but nothing authenticates Atlas or protects its answers without https"
            ]
        return []

    def secret_set(self) -> bool:
        """Whether the connection has a password or a Knox token, never reading it."""
        return bool(self._secret)

    def secret(self) -> str:
        """Return the password or the Knox token, read again when its file was rotated."""
        return self._secret.value() if isinstance(self._secret, FileSecret) else self._secret

    def secret_stamp(self) -> str:
        """A value that changes when the secret's file changes, never the secret; empty for a
        secret given in the environment, which cannot change while the server runs."""
        return self._secret.stamp() if isinstance(self._secret, FileSecret) else ""

    def account(self) -> str:
        """The server's own Atlas account, as the audit names it: the user, the principal,
        ``knox-token`` for a Knox token, empty in the ``jwt`` mode."""
        if self.auth == BASIC:
            return self.user
        if self.auth == KERBEROS:
            return self.principal
        return "knox-token" if self.auth == KNOX else ""

    def describe(self) -> list[str]:
        """Lines ``--check`` prints: the mode, the account and the addresses by count, never
        an address or a secret."""
        lines = [
            f"atlas: {len(self.urls)} address(es), identity mode {self.identity_mode}, "
            f"authentication {self.auth}"
        ]
        if self.clusters:
            lines.append(
                f"atlas: Trino catalogs mapped to clusters: {', '.join(sorted(self.clusters))}; "
                f"table types {', '.join(self.table_types)}"
            )
        return lines


def _urls(env: Mapping[str, str]) -> tuple[str, ...]:
    """The addresses of ``ATLAS_URL``, without a trailing slash; the message never shows one."""
    urls = tuple(u.strip().rstrip("/") for u in env.get("ATLAS_URL", "").split(",") if u.strip())
    if not urls:
        raise ValueError("ATLAS_URL is not set")
    for url in urls:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("ATLAS_URL: each address must be an http or https URL with a host")
        if parts.username or parts.password:
            raise ValueError("ATLAS_URL: an address must not hold credentials")
        if parts.query or parts.fragment or "?" in url or "#" in url:
            raise ValueError("ATLAS_URL: an address must not hold a query or a fragment")
        try:
            parts.port
        except ValueError:
            raise ValueError(
                "ATLAS_URL: an address has a port that is not a valid number"
            ) from None
    return urls


def _plain(url: str, proxied: bool = False) -> bool:
    """Whether ``url`` is plain http that leaves the host: http to a loopback address (a
    sidecar, a port forwarded to this host, a local Atlas) does not, unless a proxy
    (``proxied``) carries it over the network."""
    parts = urlsplit(url)
    if parts.scheme != "http":
        return False
    if proxied:
        return True
    host = (parts.hostname or "").lower()
    if host == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


def _clusters(env: Mapping[str, str]) -> Mapping[str, str]:
    """``ATLAS_CLUSTERS``, its catalogs folded to lower case as Trino lists them; empty when
    unset."""
    text = env.get("ATLAS_CLUSTERS", "").strip()
    if not text:
        return MappingProxyType({})
    try:
        clusters = json.loads(text)
    except ValueError:
        raise ValueError("ATLAS_CLUSTERS is not JSON") from None
    if not isinstance(clusters, dict) or not clusters:
        raise ValueError("ATLAS_CLUSTERS must map each Trino catalog to an Atlas cluster")
    folded: dict[str, str] = {}
    for catalog, cluster in clusters.items():
        if not catalog.strip() or not isinstance(cluster, str) or not cluster.strip():
            raise ValueError("ATLAS_CLUSTERS must map each Trino catalog to an Atlas cluster")
        key = catalog.strip().lower()
        if key in folded:
            raise ValueError("ATLAS_CLUSTERS names a catalog twice once folded to lower case")
        folded[key] = cluster.strip()
    return MappingProxyType(folded)


def _catalog_table_types(
    env: Mapping[str, str], clusters: Mapping[str, str], types: tuple[str, ...]
) -> Mapping[str, tuple[str, ...]]:
    """``ATLAS_CATALOG_TABLE_TYPES``: the entity types of the tables each Trino catalog reads,
    among ``ATLAS_TABLE_TYPES``; a catalog it leaves out reads them all."""
    text = env.get("ATLAS_CATALOG_TABLE_TYPES", "").strip()
    if not text:
        return MappingProxyType({})
    try:
        given = json.loads(text)
    except ValueError:
        raise ValueError("ATLAS_CATALOG_TABLE_TYPES is not JSON") from None
    if not isinstance(given, dict):
        raise ValueError("ATLAS_CATALOG_TABLE_TYPES must map Trino catalogs to lists of types")
    out: dict[str, tuple[str, ...]] = {}
    for catalog, own in given.items():
        key = catalog.strip().lower()
        if key not in clusters or key in out:
            raise ValueError(
                "ATLAS_CATALOG_TABLE_TYPES must name catalogs of ATLAS_CLUSTERS, each once"
            )
        if not isinstance(own, list) or not own or not all(t in types for t in own):
            raise ValueError(
                "ATLAS_CATALOG_TABLE_TYPES must give each catalog a list of types of "
                "ATLAS_TABLE_TYPES"
            )
        out[key] = tuple(own)
    return MappingProxyType(out)


def _positive(env: Mapping[str, str], name: str, default: float) -> float:
    text = env.get(name, "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name} must be a positive number") from None
    if not 0 < value < float("inf"):
        raise ValueError(f"{name} must be a positive number")
    return value


def _integer(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    text = env.get(name, "").strip()
    if not text:
        return default
    if not text.isdecimal() or not low <= int(text) <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}")
    return int(text)


def _connect_timeout(env: Mapping[str, str]) -> float:
    connect = _positive(env, "ATLAS_CONNECT_TIMEOUT_SECONDS", DEFAULT_CONNECT_TIMEOUT_SECONDS)
    timeout = _positive(env, "ATLAS_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)
    if connect >= timeout:
        raise ValueError(
            "ATLAS_CONNECT_TIMEOUT_SECONDS must be below ATLAS_TIMEOUT_SECONDS: "
            "lower it or raise ATLAS_TIMEOUT_SECONDS"
        )
    return connect


def _verify(env: Mapping[str, str]) -> ssl.SSLContext | bool:
    path = env.get("ATLAS_CA_BUNDLE", "").strip()
    if not path:
        return True
    try:
        return ssl.create_default_context(cafile=path)
    except (OSError, ssl.SSLError) as exc:
        raise ValueError(f"ATLAS_CA_BUNDLE: cannot read the file ({type(exc).__name__})") from None


def _ca_digest(env: Mapping[str, str]) -> str:
    """The SHA-256 of the file of ``ATLAS_CA_BUNDLE`` (read by `_verify` first)."""
    path = env.get("ATLAS_CA_BUNDLE", "").strip()
    if not path:
        return ""
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _check_user(env: Mapping[str, str], mode: str, principal: str) -> str:
    """``ATLAS_IMPERSONATION_CHECK_USER``: required in the ``impersonation`` mode, a user name
    the proxy-user rule allows, other than the principal's own (or the check proves nothing)."""
    user = env.get("ATLAS_IMPERSONATION_CHECK_USER", "").strip()
    if mode != IMPERSONATION:
        return ""
    if not user:
        raise ValueError(
            "ATLAS_IDENTITY_MODE=impersonation needs ATLAS_IMPERSONATION_CHECK_USER: a user the "
            "proxy-user rule allows, which the server asks Atlas to serve before it starts"
        )
    if not USER_NAME.fullmatch(user):
        raise ValueError(
            "ATLAS_IMPERSONATION_CHECK_USER must be a user name: letters, digits, '.', '_', '@' "
            "and '-', 256 characters at most"
        )
    own = principal.split("@", 1)[0].split("/", 1)[0].lower()
    if user.split("@", 1)[0].lower() == own:
        raise ValueError(
            "ATLAS_IMPERSONATION_CHECK_USER must be another user than the server's principal: "
            "Atlas serves the principal whether or not it honours doAs"
        )
    return user


def _proxy(env: Mapping[str, str]) -> str:
    proxy = env.get("ATLAS_PROXY", "").strip()
    if proxy:
        parts = urlsplit(proxy)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("ATLAS_PROXY must be an http or https URL with a host")
    return proxy


def _set(env: Mapping[str, str], names: tuple[str, ...]) -> list[str]:
    return [name for name in names if env.get(name, "").strip()]


def _kerberos(env: Mapping[str, str]) -> dict:
    for name in ("ATLAS_PRINCIPAL", "ATLAS_KEYTAB"):
        if not env.get(name, "").strip():
            raise ValueError(f"ATLAS_AUTH=kerberos needs {name}")
    if _set(env, _BASIC_SETTINGS):
        raise ValueError("ATLAS_AUTH=kerberos does not take a user, a password or a token")
    spn = env.get("ATLAS_SPN", "").strip()
    service, at, host = spn.partition("@")
    if spn and (not at or not service or not host):
        raise ValueError("ATLAS_SPN must read <service>@<host>, such as HTTP@atlas.example")
    keytab = env["ATLAS_KEYTAB"].strip()
    if not os.path.isfile(keytab) or not os.access(keytab, os.R_OK):
        raise ValueError("ATLAS_KEYTAB: the file cannot be read")
    load_spnego()
    return {
        "spn": spn,
        "auth": KERBEROS,
        "principal": env["ATLAS_PRINCIPAL"].strip(),
        "keytab": keytab,
    }


def _account(env: Mapping[str, str]) -> dict:
    """The authentication of the ``service`` mode, by keyword of ``AtlasSettings``."""
    auth = env.get("ATLAS_AUTH", "").strip().lower()
    if auth == KERBEROS:
        return _kerberos(env)
    if auth not in ("", BASIC, KNOX):
        raise ValueError("ATLAS_AUTH must be basic, knox or kerberos")
    if _set(env, _KERBEROS_SETTINGS):
        raise ValueError("ATLAS_PRINCIPAL, ATLAS_KEYTAB and ATLAS_SPN need ATLAS_AUTH=kerberos")
    user = env.get("ATLAS_USER", "").strip()
    password = secret_setting(env, "ATLAS_PASSWORD")
    token = secret_setting(env, "ATLAS_KNOX_TOKEN")
    if token and (user or password):
        raise ValueError("set either ATLAS_USER and ATLAS_PASSWORD, or ATLAS_KNOX_TOKEN")
    if auth == KNOX and not token:
        raise ValueError("ATLAS_AUTH=knox needs ATLAS_KNOX_TOKEN or ATLAS_KNOX_TOKEN_FILE")
    if token:
        return {"auth": KNOX, "_secret": token}
    if not user and not password:
        raise ValueError(
            "ATLAS_IDENTITY_MODE=service needs an account: ATLAS_USER and ATLAS_PASSWORD, "
            "ATLAS_KNOX_TOKEN, or ATLAS_AUTH=kerberos"
        )
    if not password:
        raise ValueError("ATLAS_USER is set without ATLAS_PASSWORD or ATLAS_PASSWORD_FILE")
    if not user:
        raise ValueError("ATLAS_PASSWORD is set without ATLAS_USER")
    return {"auth": BASIC, "user": user, "_secret": password}


def _auth(env: Mapping[str, str], mode: str, urls: tuple[str, ...]) -> dict:
    """The authentication of the server's own requests in ``mode``."""
    proxied = bool(env.get("ATLAS_PROXY", "").strip())

    def plain(url: str) -> bool:
        return _plain(url, proxied)

    if mode == JWT:
        named = _set(env, ("ATLAS_AUTH", *_BASIC_SETTINGS, *_KERBEROS_SETTINGS))
        if named:
            raise ValueError(
                f"ATLAS_IDENTITY_MODE=jwt reads Atlas with the caller's exchanged token and "
                f"takes no account of its own: unset {', '.join(named)}"
            )
        if any(plain(url) for url in urls):
            raise ValueError(
                "ATLAS_IDENTITY_MODE=jwt sends the caller's token with each request: every "
                "address of ATLAS_URL must be https"
            )
        return {"auth": NONE}
    if mode == IMPERSONATION:
        if env.get("ATLAS_AUTH", "").strip().lower() != KERBEROS:
            raise ValueError(
                "ATLAS_IDENTITY_MODE=impersonation authenticates the server's own account with "
                "Kerberos, which Atlas requires to honour doAs: set ATLAS_AUTH=kerberos, "
                "ATLAS_PRINCIPAL and ATLAS_KEYTAB"
            )
        if any(plain(url) for url in urls):
            raise ValueError(
                "ATLAS_IDENTITY_MODE=impersonation names the caller in each request (doAs): "
                "every address of ATLAS_URL must be https"
            )
        return _kerberos(env)
    if mode != SERVICE:
        raise ValueError("ATLAS_IDENTITY_MODE must be jwt, impersonation or service")
    auth = _account(env)
    if auth["auth"] in (BASIC, KNOX) and any(plain(url) for url in urls):
        raise ValueError(
            "ATLAS_PASSWORD or ATLAS_KNOX_TOKEN (or its file) is set but an address of "
            "ATLAS_URL is not https"
        )
    return auth


def read_settings(env: Mapping[str, str]) -> AtlasSettings:
    """Read and check every ``ATLAS_*`` setting of the connection; raises ``ValueError`` on
    the first wrong one."""
    urls = _urls(env)
    mode = env.get("ATLAS_IDENTITY_MODE", JWT).strip().lower() or JWT
    auth = _auth(env, mode, urls)
    check_user = _check_user(env, mode, str(auth.get("principal", "")))
    types = tuple(
        dict.fromkeys(
            t.strip()
            for t in env.get("ATLAS_TABLE_TYPES", ",".join(DEFAULT_TABLE_TYPES)).split(",")
            if t.strip()
        )
    )
    if not types:
        raise ValueError("ATLAS_TABLE_TYPES names no entity type")
    if len(types) > MAX_TABLE_TYPES:
        # describe_catalog_table asks Atlas once for each, in turn.
        raise ValueError(f"ATLAS_TABLE_TYPES names more than {MAX_TABLE_TYPES} entity types")
    if not all(TYPE_NAME.fullmatch(t) for t in types):
        raise ValueError(
            "ATLAS_TABLE_TYPES must name entity types: letters, digits, '_', '.' and '-', "
            "starting with a letter or '_'"
        )
    clusters = _clusters(env)
    return AtlasSettings(
        urls,
        identity_mode=mode,
        clusters=clusters,
        table_types=types,
        catalog_table_types=_catalog_table_types(env, clusters, types),
        timeout_seconds=_positive(env, "ATLAS_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS),
        connect_timeout_seconds=_connect_timeout(env),
        max_concurrent_requests=_integer(
            env,
            "ATLAS_MAX_CONCURRENT_REQUESTS",
            DEFAULT_MAX_CONCURRENT_REQUESTS,
            1,
            MAX_CONCURRENT_REQUESTS,
        ),
        max_response_bytes=_integer(
            env,
            "ATLAS_MAX_RESPONSE_BYTES",
            DEFAULT_MAX_RESPONSE_BYTES,
            MIN_RESPONSE_BYTES,
            MAX_RESPONSE_BYTES,
        ),
        check_user=check_user,
        verify=_verify(env),
        ca_sha256=_ca_digest(env),
        proxy=_proxy(env),
        **auth,
    )
