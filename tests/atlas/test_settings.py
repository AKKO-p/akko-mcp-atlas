"""The settings of the connection to Atlas: every wrong one refuses the start, and no
message names an address, a proxy or a secret."""

import ssl

import certifi
import pytest

from akko_mcp_atlas.atlas.secrets import FileSecret
from akko_mcp_atlas.atlas.settings import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_MAX_CONCURRENT_REQUESTS,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_TABLE_TYPES,
    DEFAULT_TIMEOUT_SECONDS,
    AtlasSettings,
    read_settings,
)
from tests.atlas.fake_spnego import install

HTTPS = "https://atlas.example:21443"
BASIC = {"ATLAS_URL": HTTPS, "ATLAS_IDENTITY_MODE": "service", "ATLAS_USER": "svc"}
BASIC_PW = {**BASIC, "ATLAS_PASSWORD": "s3cret-pw"}
JWT = {"ATLAS_URL": HTTPS}


@pytest.fixture
def keytab(tmp_path):
    """A keytab file that can be read: the settings check it at start."""
    path = tmp_path / "svc.keytab"
    path.write_bytes(b"\x05\x02 not a real keytab")
    return str(path)


@pytest.fixture
def kerberos(monkeypatch, keytab):
    """The env of a Kerberos service account, with a stand-in for pyspnego."""
    install(monkeypatch)
    return {
        "ATLAS_URL": HTTPS,
        "ATLAS_IDENTITY_MODE": "service",
        "ATLAS_AUTH": "kerberos",
        "ATLAS_PRINCIPAL": "svc@EXAMPLE.TEST",
        "ATLAS_KEYTAB": keytab,
    }


def test_jwt_is_the_default_mode_and_holds_no_account():
    """Unset, the mode is jwt: each request carries the caller's token, none of the server."""
    s = read_settings(JWT)
    assert (s.identity_mode, s.auth, s.account(), s.secret()) == ("jwt", "none", "", "")
    assert s.urls == (HTTPS,)
    assert s.table_types == DEFAULT_TABLE_TYPES
    assert s.timeout_seconds == DEFAULT_TIMEOUT_SECONDS
    assert s.connect_timeout_seconds == DEFAULT_CONNECT_TIMEOUT_SECONDS
    assert s.max_concurrent_requests == DEFAULT_MAX_CONCURRENT_REQUESTS
    assert s.max_response_bytes == DEFAULT_MAX_RESPONSE_BYTES
    assert s.verify is True and s.proxy == ""
    assert s.warnings() == []
    # An empty mode is the default too.
    assert read_settings({**JWT, "ATLAS_IDENTITY_MODE": "  "}).identity_mode == "jwt"


@pytest.mark.parametrize(
    "name",
    [
        "ATLAS_AUTH",
        "ATLAS_USER",
        "ATLAS_PASSWORD",
        "ATLAS_PASSWORD_FILE",
        "ATLAS_KNOX_TOKEN",
        "ATLAS_KNOX_TOKEN_FILE",
        "ATLAS_PRINCIPAL",
        "ATLAS_KEYTAB",
        "ATLAS_SPN",
    ],
)
def test_jwt_refuses_an_account_of_its_own(name):
    """The jwt mode holds no secret for nothing: any account setting refuses the start."""
    with pytest.raises(ValueError, match=f"unset {name}") as raised:
        read_settings({**JWT, "ATLAS_IDENTITY_MODE": "jwt", name: "x-secret-x"})
    assert "x-secret-x" not in str(raised.value)


def test_jwt_needs_https_except_on_loopback():
    """The caller's token never crosses the network in clear: http only to loopback."""
    with pytest.raises(ValueError, match="must be https"):
        read_settings({"ATLAS_URL": f"{HTTPS},http://atlas-b.example:21000"})
    for local in ("http://localhost:21000", "http://127.0.0.5:21000", "http://[::1]:21000"):
        assert read_settings({"ATLAS_URL": local}).urls == (local,)


@pytest.mark.parametrize(
    ("url", "says"),
    [
        ("", "ATLAS_URL is not set"),
        (" , ", "ATLAS_URL is not set"),
        ("ftp://atlas.example", "http or https URL with a host"),
        ("https://", "http or https URL with a host"),
        ("https://u:p@atlas.example", "must not hold credentials"),
        ("https://u@atlas.example", "must not hold credentials"),
        ("https://atlas.example/?q=1", "must not hold a query"),
        ("https://atlas.example/?", "must not hold a query"),
        ("https://atlas.example/#frag", "must not hold a query"),
        ("https://atlas.example/#", "must not hold a query"),
        ("https://atlas.example:99999", "port that is not a valid number"),
        ("https://atlas.example:port", "port that is not a valid number"),
    ],
)
def test_each_address_is_checked(url, says):
    """A wrong address refuses the start, and the message never quotes it."""
    with pytest.raises(ValueError, match=says) as raised:
        read_settings({"ATLAS_URL": url})
    if url.strip(" ,"):
        assert url not in str(raised.value)


def test_addresses_lose_their_trailing_slash():
    """Paths are joined to the address: no double slash."""
    s = read_settings({"ATLAS_URL": f" {HTTPS}/ , https://atlas-b.example/gw/ ,"})
    assert s.urls == (HTTPS, "https://atlas-b.example/gw")


def test_an_unknown_mode_is_refused():
    """Only the three modes start."""
    with pytest.raises(ValueError, match="must be jwt, impersonation or service"):
        read_settings({**JWT, "ATLAS_IDENTITY_MODE": "anonymous"})


def test_service_basic_account():
    """A Basic account: the user is the audited account, the password stays out of repr."""
    s = read_settings(BASIC_PW)
    assert (s.identity_mode, s.auth, s.user, s.account()) == ("service", "basic", "svc", "svc")
    assert s.secret() == "s3cret-pw"
    assert "s3cret-pw" not in repr(s)
    assert s.warnings() == []
    explicit = read_settings({**BASIC_PW, "ATLAS_AUTH": " BASIC "})
    assert explicit.auth == "basic"


def test_service_knox_token(tmp_path):
    """A Knox token, inline or from a file; the audit names it knox-token, never the token."""
    s = read_settings({**JWT, "ATLAS_IDENTITY_MODE": "service", "ATLAS_KNOX_TOKEN": "tok-1"})
    assert (s.auth, s.account(), s.secret()) == ("knox", "knox-token", "tok-1")
    path = tmp_path / "knox"
    path.write_text("tok-2\n")
    s = read_settings(
        {
            **JWT,
            "ATLAS_IDENTITY_MODE": "service",
            "ATLAS_AUTH": "knox",
            "ATLAS_KNOX_TOKEN_FILE": str(path),
        }
    )
    assert isinstance(s._secret, FileSecret) and s.secret() == "tok-2"
    assert "tok-2" not in repr(s)


def test_service_password_from_a_file(tmp_path):
    """A password file is read again on rotation."""
    path = tmp_path / "pw"
    path.write_text("first")
    s = read_settings({**BASIC, "ATLAS_PASSWORD_FILE": str(path)})
    assert s.secret() == "first"
    path.write_text("second, rotated")
    assert s.secret() == "second, rotated"


@pytest.mark.parametrize(
    ("env", "says"),
    [
        ({"ATLAS_AUTH": "digest"}, "must be basic, knox or kerberos"),
        ({"ATLAS_PRINCIPAL": "p"}, "need ATLAS_AUTH=kerberos"),
        ({"ATLAS_KEYTAB": "k"}, "need ATLAS_AUTH=kerberos"),
        ({"ATLAS_SPN": "HTTP@h"}, "need ATLAS_AUTH=kerberos"),
        ({"ATLAS_KNOX_TOKEN": "t"}, "set either ATLAS_USER and ATLAS_PASSWORD, or"),
        ({"ATLAS_USER": None, "ATLAS_PASSWORD": "p", "ATLAS_KNOX_TOKEN": "t"}, "set either"),
        ({"ATLAS_USER": None, "ATLAS_AUTH": "knox"}, "knox needs ATLAS_KNOX_TOKEN"),
        ({"ATLAS_USER": None}, "service needs an account"),
        ({}, "ATLAS_USER is set without ATLAS_PASSWORD"),
        ({"ATLAS_USER": None, "ATLAS_PASSWORD": "p"}, "ATLAS_PASSWORD is set without ATLAS_USER"),
    ],
)
def test_service_account_mistakes_refuse_the_start(env, says):
    """An account half set, or two at once, is never silently picked."""
    merged = {k: v for k, v in {**BASIC, **env}.items() if v is not None}
    with pytest.raises(ValueError, match=says):
        read_settings(merged)


def test_a_password_or_a_token_never_goes_over_plain_http():
    """Basic and Knox over http to another host are refused; loopback is allowed."""
    for env in (BASIC_PW, {**JWT, "ATLAS_IDENTITY_MODE": "service", "ATLAS_KNOX_TOKEN": "t"}):
        with pytest.raises(ValueError, match="is not https"):
            read_settings({**env, "ATLAS_URL": "http://10.0.0.7:21000"})
        assert read_settings({**env, "ATLAS_URL": "http://LOCALHOST:21000"}).warnings() == []


def test_service_kerberos(kerberos):
    """Kerberos: the principal is the audited account; the keytab path stays out of repr."""
    s = read_settings(kerberos)
    assert (s.auth, s.principal, s.account(), s.spn) == (
        "kerberos",
        "svc@EXAMPLE.TEST",
        "svc@EXAMPLE.TEST",
        "",
    )
    assert s.keytab == kerberos["ATLAS_KEYTAB"]
    assert kerberos["ATLAS_KEYTAB"] not in repr(s)
    assert s.warnings() == []
    s = read_settings({**kerberos, "ATLAS_SPN": "HTTP@atlas.example.test"})
    assert s.spn == "HTTP@atlas.example.test"


def test_kerberos_over_plain_http_starts_with_a_warning(kerberos):
    """Kerberos authenticates the account, not Atlas: http starts but is said."""
    s = read_settings({**kerberos, "ATLAS_URL": f"{HTTPS},http://atlas-b.example:21000"})
    (warning,) = s.warnings()
    assert "without https" in warning and "atlas-b" not in warning


@pytest.mark.parametrize(
    ("env", "says"),
    [
        ({"ATLAS_PRINCIPAL": " "}, "needs ATLAS_PRINCIPAL"),
        ({"ATLAS_KEYTAB": ""}, "needs ATLAS_KEYTAB"),
        ({"ATLAS_USER": "u"}, "does not take a user, a password or a token"),
        ({"ATLAS_KNOX_TOKEN_FILE": "/x"}, "does not take a user"),
        ({"ATLAS_SPN": "HTTP"}, "ATLAS_SPN must read"),
        ({"ATLAS_SPN": "@host"}, "ATLAS_SPN must read"),
        ({"ATLAS_SPN": "HTTP@"}, "ATLAS_SPN must read"),
    ],
)
def test_kerberos_mistakes_refuse_the_start(kerberos, env, says):
    """A Kerberos account half set, or mixed with another, refuses the start."""
    with pytest.raises(ValueError, match=says):
        read_settings({**kerberos, **env})


def test_the_keytab_must_be_a_readable_file(kerberos, tmp_path):
    """A missing keytab or a directory refuses the start, without naming the path."""
    for path in (str(tmp_path / "gone.keytab"), str(tmp_path)):
        with pytest.raises(ValueError, match="ATLAS_KEYTAB: the file cannot be read") as raised:
            read_settings({**kerberos, "ATLAS_KEYTAB": path})
        assert path not in str(raised.value)


def test_impersonation_needs_kerberos_and_https(kerberos):
    """doAs is honoured only for a Kerberos account, and only over https."""
    env = {
        **kerberos,
        "ATLAS_IDENTITY_MODE": "impersonation",
        "ATLAS_IMPERSONATION_CHECK_USER": "probe",
    }
    s = read_settings(env)
    assert (s.identity_mode, s.auth, s.check_user) == ("impersonation", "kerberos", "probe")
    for auth in ("basic", ""):
        with pytest.raises(ValueError, match="set ATLAS_AUTH=kerberos"):
            read_settings({**env, "ATLAS_AUTH": auth})
    with pytest.raises(ValueError, match="names the caller in each request"):
        read_settings({**env, "ATLAS_URL": "http://atlas.example:21000"})
    assert read_settings({**env, "ATLAS_URL": "http://127.0.0.1:21000"}).warnings() == []


@pytest.mark.parametrize(
    ("user", "says"),
    [
        (None, "needs ATLAS_IMPERSONATION_CHECK_USER"),
        ("  ", "needs ATLAS_IMPERSONATION_CHECK_USER"),
        ("bob smith", "must be a user name"),
        ("bob&doAs=admin", "must be a user name"),
        ("SVC", "another user than the server's principal"),
        ("svc@OTHER.REALM", "another user than the server's principal"),
    ],
)
def test_impersonation_needs_a_check_user_other_than_the_principal(kerberos, user, says):
    """The check proves nothing with the principal's own name: Atlas serves it whether or not
    it honours doAs."""
    env = {**kerberos, "ATLAS_IDENTITY_MODE": "impersonation", "ATLAS_PRINCIPAL": "svc/h@R"}
    if user is not None:
        env["ATLAS_IMPERSONATION_CHECK_USER"] = user
    with pytest.raises(ValueError, match=says):
        read_settings(env)
    assert read_settings({**kerberos, "ATLAS_IMPERSONATION_CHECK_USER": "x"}).check_user == ""


def test_clusters_are_folded_to_lower_case():
    """Trino lists catalogs in lower case: the map is folded, and read-only."""
    s = read_settings({**JWT, "ATLAS_CLUSTERS": '{" Hive ": " cm ", "ice": "cm2"}'})
    assert dict(s.clusters) == {"hive": "cm", "ice": "cm2"}
    with pytest.raises(TypeError):
        s.clusters["x"] = "y"  # type: ignore[index]
    assert s.describe() == [
        "atlas: 1 address(es), identity mode jwt, authentication none",
        "atlas: Trino catalogs mapped to clusters: hive, ice; "
        "table types hive_table, iceberg_table",
    ]
    assert read_settings(JWT).describe() == [
        "atlas: 1 address(es), identity mode jwt, authentication none"
    ]


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("{not json", "ATLAS_CLUSTERS is not JSON"),
        ("[]", "must map each Trino catalog"),
        ("{}", "must map each Trino catalog"),
        ('{" ": "cm"}', "must map each Trino catalog"),
        ('{"hive": 1}', "must map each Trino catalog"),
        ('{"hive": " "}', "must map each Trino catalog"),
        ('{"Hive": "a", "hive": "b"}', "names a catalog twice"),
    ],
)
def test_wrong_clusters_refuse_the_start(text, says):
    """A cluster map that cannot be trusted is refused rather than half applied."""
    with pytest.raises(ValueError, match=says):
        read_settings({**JWT, "ATLAS_CLUSTERS": text})


def test_table_types_are_deduplicated_and_never_empty():
    """At least one entity type is looked up, each once."""
    s = read_settings({**JWT, "ATLAS_TABLE_TYPES": " hive_table, ,hive_table,x "})
    assert s.table_types == ("hive_table", "x")
    with pytest.raises(ValueError, match="names no entity type"):
        read_settings({**JWT, "ATLAS_TABLE_TYPES": " , "})


@pytest.mark.parametrize(
    ("value", "says"),
    [
        ("hive_table,hive table", "must name entity types"),
        ("hive_table,1table", "must name entity types"),
        ("hive_table,a/b", "must name entity types"),
        ("x" * 256, "must name entity types"),
        (",".join(f"t{i}" for i in range(9)), "more than 8 entity types"),
    ],
)
def test_table_types_must_be_type_names_and_few(value, says):
    """describe_catalog_table asks Atlas once for each type, in turn: a name that is no type
    name, or more than 8 of them, refuses to start."""
    with pytest.raises(ValueError, match=says):
        read_settings({**JWT, "ATLAS_TABLE_TYPES": value})
    eight = ",".join(f"t{i}" for i in range(8)) + ",iceberg.table-v2"
    assert len(read_settings({**JWT, "ATLAS_TABLE_TYPES": eight[3:]}).table_types) == 8


@pytest.mark.parametrize("value", ["abc", "0", "-1", "inf", "nan"])
@pytest.mark.parametrize("name", ["ATLAS_TIMEOUT_SECONDS", "ATLAS_CONNECT_TIMEOUT_SECONDS"])
def test_timeouts_must_be_positive_numbers(name, value):
    """A timeout of nothing, forever or garbage is refused."""
    with pytest.raises(ValueError, match=f"{name} must be a positive number"):
        read_settings({**JWT, name: value})


def test_the_connect_timeout_is_below_the_timeout():
    """A silent address gives way to the next within the request's budget."""
    s = read_settings({**JWT, "ATLAS_TIMEOUT_SECONDS": "5", "ATLAS_CONNECT_TIMEOUT_SECONDS": "1.5"})
    assert (s.timeout_seconds, s.connect_timeout_seconds) == (5.0, 1.5)
    with pytest.raises(ValueError, match="must be below ATLAS_TIMEOUT_SECONDS"):
        read_settings({**JWT, "ATLAS_TIMEOUT_SECONDS": "2", "ATLAS_CONNECT_TIMEOUT_SECONDS": "2"})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ATLAS_MAX_CONCURRENT_REQUESTS", "0"),
        ("ATLAS_MAX_CONCURRENT_REQUESTS", "257"),
        ("ATLAS_MAX_CONCURRENT_REQUESTS", "-1"),
        ("ATLAS_MAX_CONCURRENT_REQUESTS", "two"),
        ("ATLAS_MAX_RESPONSE_BYTES", "1048575"),
        ("ATLAS_MAX_RESPONSE_BYTES", str(2**31 + 1)),
        ("ATLAS_MAX_RESPONSE_BYTES", "1e6"),
    ],
)
def test_bounds_are_integers_in_range(name, value):
    """No bound lets the server hold unbounded requests or bodies."""
    with pytest.raises(ValueError, match=f"{name} must be an integer between"):
        read_settings({**JWT, name: value})


def test_bounds_within_range_are_kept():
    """The bounds given are the bounds used."""
    s = read_settings(
        {**JWT, "ATLAS_MAX_CONCURRENT_REQUESTS": "256", "ATLAS_MAX_RESPONSE_BYTES": "1048576"}
    )
    assert (s.max_concurrent_requests, s.max_response_bytes) == (256, 1_048_576)


def test_a_ca_bundle_is_a_context_or_refuses_the_start(tmp_path):
    """Certificates are checked against the bundle; a bundle that cannot be read stops the
    start, without its path."""
    s = read_settings({**JWT, "ATLAS_CA_BUNDLE": certifi.where()})
    assert isinstance(s.verify, ssl.SSLContext)
    bad = tmp_path / "bad.pem"
    bad.write_text("not a certificate")
    for path in (str(tmp_path / "missing.pem"), str(bad)):
        with pytest.raises(ValueError, match="ATLAS_CA_BUNDLE: cannot read the file") as raised:
            read_settings({**JWT, "ATLAS_CA_BUNDLE": path})
        assert path not in str(raised.value)


def test_a_proxy_is_an_http_url_and_never_printed():
    """The proxy is used only when set, checked, and kept out of repr."""
    s = read_settings({**JWT, "ATLAS_PROXY": "http://u:p@proxy.example:3128"})
    assert s.proxy == "http://u:p@proxy.example:3128"
    assert "proxy.example" not in repr(s)
    for proxy in ("socks5://proxy.example:1080", "http://"):
        with pytest.raises(ValueError, match="ATLAS_PROXY must be an http or https URL") as raised:
            read_settings({**JWT, "ATLAS_PROXY": proxy})
        assert "proxy.example" not in str(raised.value)


def test_settings_built_directly_have_safe_defaults():
    """The dataclass alone is the jwt mode with no account."""
    s = AtlasSettings((HTTPS,))
    assert (s.identity_mode, s.auth, s.account(), s.secret(), s.warnings()) == (
        "jwt",
        "none",
        "",
        "",
        [],
    )


CATALOGS = {**JWT, "ATLAS_CLUSTERS": '{"hive": "primary", "Lake": "primary"}'}


def test_a_catalog_may_be_told_the_table_types_it_reads():
    """Folded to lower case as ATLAS_CLUSTERS; unset or blank, every catalog reads them all."""
    given = {**CATALOGS, "ATLAS_CATALOG_TABLE_TYPES": '{"LAKE": ["iceberg_table"]}'}
    assert dict(read_settings(given).catalog_table_types) == {"lake": ("iceberg_table",)}
    assert dict(read_settings(CATALOGS).catalog_table_types) == {}


@pytest.mark.parametrize(
    ("value", "says"),
    [
        ("{", "is not JSON"),
        ("[]", "must map Trino catalogs"),
        ('{"other": ["hive_table"]}', "catalogs of ATLAS_CLUSTERS"),
        ('{"lake": ["hive_table"], "LAKE": ["hive_table"]}', "each once"),
        ('{"lake": "hive_table"}', "a list of types"),
        ('{"lake": []}', "a list of types"),
        ('{"lake": ["kafka_topic"]}', "a list of types"),
        ('{"lake": [1]}', "a list of types"),
    ],
)
def test_the_table_types_of_the_catalogs_are_checked(value, says):
    """An unknown catalog or type refuses to start: it would hide trino_names in silence."""
    with pytest.raises(ValueError, match=says):
        read_settings({**CATALOGS, "ATLAS_CATALOG_TABLE_TYPES": value})
