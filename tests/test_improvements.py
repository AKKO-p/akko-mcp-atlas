"""The second audit's lots 2 to 4: the model cache, the pages of long lists, the hints, the
DSL page clauses, the proxy, doAs after a redirect, the metrics, the audit's target and
requests, the annotations a tool states."""

import asyncio
import logging

import httpx
import pytest

from akko_mcp_atlas import tools as tools_module
from akko_mcp_atlas.atlas import client as client_module
from akko_mcp_atlas.atlas.client import AtlasClient, Credentials
from akko_mcp_atlas.atlas.settings import _plain, read_settings
from akko_mcp_atlas.atlas.spnego import _challenge
from akko_mcp_atlas.metrics import Metrics
from akko_mcp_atlas.token_exchange import TokenExchange
from akko_mcp_atlas.tooling import Registrar
from tests.atlas.test_client import transport
from tests.atlas_double import (
    GLOSSARY_GUID,
    TABLE_GUID,
    TERM_GUID,
    FakeAtlas,
    error,
    header,
    paged,
    table_entity,
)
from tests.test_token_exchange import _cfg, _IdP
from tests.test_tools import run
from tests.tool_doubles import atlas_tools, settings

TYPEDEFS = "/api/atlas/v2/types/typedefs/headers"


@pytest.fixture(autouse=True)
def _quiet_http():
    """httpx logs each request at INFO: not what these tests read."""
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _val(metrics, name, **labels):
    return metrics.registry.get_sample_value(name, labels or None) or 0.0


# the model cache


def test_the_type_definitions_are_kept_for_a_while(monkeypatch):
    """list_types twice: Atlas asked once; past CACHE_SECONDS, asked again."""
    now = [1000.0]
    monkeypatch.setattr(tools_module.time, "monotonic", lambda: now[0])
    mcp, _, fake, _ = atlas_tools()
    first = run(mcp, "list_types")
    assert run(mcp, "list_types") == first
    assert fake.paths().count(TYPEDEFS) == 1
    now[0] += tools_module.CACHE_SECONDS
    run(mcp, "list_types")
    assert fake.paths().count(TYPEDEFS) == 2


def test_the_cache_keeps_the_latest_answers_and_never_a_failure(monkeypatch):
    """CACHE_ENTRIES: the oldest answer goes first; a failure is asked again."""
    monkeypatch.setattr(tools_module, "CACHE_ENTRIES", 1)
    mcp, _, fake, _ = atlas_tools()
    run(mcp, "list_types", category="entity")
    run(mcp, "list_types", category="classification")  # full: "entity" goes
    run(mcp, "list_types", category="entity")
    assert fake.paths().count(TYPEDEFS) == 3
    fake.routes["/v2/types/typedef/name/nope"] = error(404, "ATLAS-404-00-001")
    for _ in range(2):
        assert run(mcp, "get_type", name="nope")["kind"] == "not_found"
    assert fake.paths().count("/api/atlas/v2/types/typedef/name/nope") == 2


def test_the_table_type_that_matched_is_tried_first_next_time():
    """The type that held a catalog's table last is asked first for its next table."""
    fake = FakeAtlas(
        {
            "/v2/entity/uniqueAttribute/type/hive_table": error(404, "ATLAS-404-00-007"),
            "/v2/entity/uniqueAttribute/type/iceberg_table": table_entity(),
        }
    )
    mcp, _, _, _ = atlas_tools(fake)
    run(mcp, "describe_catalog_table", table="hive.sales.orders")
    fake.requests.clear()
    assert run(mcp, "describe_catalog_table", table="hive.sales.orders")["guid"] == TABLE_GUID
    assert fake.paths() == ["/api/atlas/v2/entity/uniqueAttribute/type/iceberg_table"]


# describe_catalog_table: separate names, columns by pages


def test_a_table_may_be_named_by_catalog_schema_and_table():
    """catalog and schema with the bare name: as the dotted name; a bare name without its schema
    is refused."""
    mcp, _, fake, _ = atlas_tools()
    out = run(mcp, "describe_catalog_table", table="orders", catalog="hive", schema="sales")
    assert out["guid"] == TABLE_GUID
    assert dict(fake.last().url.params) == {"attr:qualifiedName": "sales.orders@cm"}
    out = run(mcp, "describe_catalog_table", table="orders", catalog="hive")
    assert out["kind"] == "invalid_argument" and "give the schema" in out["error"]


def test_the_columns_of_a_wide_table_come_by_pages():
    """max_relations columns a page; next_column_offset gives the next one."""
    mcp, _, _, _ = atlas_tools(max_relations=1)
    first = run(mcp, "describe_catalog_table", table="hive.sales.orders")
    assert [c["name"] for c in first["columns"]] == ["customer_id"]
    assert first["next_column_offset"] == 1 and first["columns_cut"] == 1
    second = run(mcp, "describe_catalog_table", table="hive.sales.orders", column_offset=1)
    assert [c["name"] for c in second["columns"]] == ["amount"]
    assert "next_column_offset" not in second
    out = run(mcp, "describe_catalog_table", table="hive.sales.orders", column_offset=-1)
    assert out["kind"] == "invalid_argument"


def test_a_page_the_byte_bound_cuts_goes_on_where_it_was_cut():
    """The bytes keep fewer columns than the page: the next page starts after the last."""
    columns = [
        {"guid": f"c{i}", "typeName": "hive_column", "attributes": {"name": f"c{i}"}}
        for i in range(40)
    ]
    entity = table_entity()
    entity["entity"]["relationshipAttributes"]["columns"] = [
        {"guid": c["guid"], "typeName": "hive_column"} for c in columns
    ]
    entity["referredEntities"] = {
        c["guid"]: {**c, "attributes": {**c["attributes"], "description": "d" * 300}}
        for c in columns
    }
    fake = FakeAtlas({"/v2/entity/uniqueAttribute/type/hive_table": entity})
    mcp, _, _, _ = atlas_tools(fake, max_result_bytes=6000)
    out = run(mcp, "describe_catalog_table", table="hive.sales.orders")
    kept = len(out["columns"])
    assert 0 < kept < 40 and out["next_column_offset"] == kept


# glossary, term and type lists by pages


def test_a_glossary_answers_its_terms_by_pages_that_atlas_cuts():
    """Each page asks Atlas for one page of terms and of categories, never the whole glossary:
    a glossary of any size answers within the bounds."""
    terms = [{"termGuid": f"t{i}", "displayText": f"T{i}"} for i in range(5)]
    categories = [{"categoryGuid": f"c{i}", "displayText": f"C{i}"} for i in range(3)]
    fake = FakeAtlas(
        {
            f"/v2/glossary/{GLOSSARY_GUID}/terms/headers": paged(terms),
            f"/v2/glossary/{GLOSSARY_GUID}/categories/headers": paged(categories),
        }
    )
    mcp, _, _, _ = atlas_tools(fake, max_relations=2)
    pages, offset = [], 0
    while offset is not None:
        out = run(mcp, "get_glossary", guid=GLOSSARY_GUID, offset=offset)
        pages.append(
            (
                [t["guid"] for t in out.get("terms", [])],
                [c["guid"] for c in out.get("categories", [])],
            )
        )
        offset = out.get("next_offset")
    assert pages == [(["t0", "t1"], ["c0", "c1"]), (["t2", "t3"], ["c2"]), (["t4"], [])]
    asked = [dict(r.url.params) for r in fake.requests if r.url.path.endswith("/terms/headers")]
    assert asked == [{"limit": "3", "offset": str(o), "sort": "ASC"} for o in (0, 2, 4)]
    assert not any(r.url.path.endswith(f"/glossary/{GLOSSARY_GUID}") for r in fake.requests)


def test_a_term_answers_its_assigned_entities_by_pages():
    assigned = [{"guid": f"e{i}", "typeName": "hive_table"} for i in range(3)]
    fake = FakeAtlas(
        {f"/v2/glossary/term/{TERM_GUID}": {"guid": TERM_GUID, "assignedEntities": assigned}}
    )
    mcp, _, _, _ = atlas_tools(fake, max_relations=2)
    first = run(mcp, "get_term", guid=TERM_GUID)
    assert [e["guid"] for e in first["assigned_entities"]] == ["e0", "e1"]
    assert first["next_offset"] == 2
    second = run(mcp, "get_term", guid=TERM_GUID, offset=2)
    assert [e["guid"] for e in second["assigned_entities"]] == ["e2"]
    assert "next_offset" not in second


def test_the_types_come_by_pages_and_a_cut_list_hints_at_the_filter():
    mcp, _, _, _ = atlas_tools(max_relations=2)
    first = run(mcp, "list_types")
    assert first["types"] == ["hive_column", "hive_table"] and first["next_offset"] == 2
    assert "name_contains" in first["hint"]
    second = run(mcp, "list_types", offset=2)
    assert second["types"] == ["kafka_topic"] and "next_offset" not in second
    narrowed = run(mcp, "list_types", name_contains="hive", offset=0)
    assert "hint" not in narrowed
    assert run(mcp, "list_types", offset=5)["types"] == []


# search: hints, approximate count, DSL page clauses


def test_a_short_page_is_not_the_last_when_atlas_counts_more():
    """Atlas counts 50 and answers 1 of a page of 10: the next page is offered, from the
    entity after the last served."""
    doc = {"approximateCount": 50, "entities": [header("g", "hive_table", "q", "n")]}
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/search/basic": doc}))
    out = run(mcp, "search_entities", query="x", limit=10)
    assert out["next_offset"] == 1 and out["approximate_count"] == 50
    doc["approximateCount"] = True  # a boolean is no count
    out = run(mcp, "search_entities", query="x", limit=10)
    assert "approximate_count" not in out and "next_offset" not in out


@pytest.mark.parametrize(
    "query",
    ["hive_table limit 10", "hive_table LIMIT 5 offset 2", "hive_table offset 3"],
)
def test_a_dsl_page_clause_is_refused(query):
    mcp, _, fake, _ = atlas_tools()
    out = run(mcp, "search_dsl", query=query)
    assert out["kind"] == "invalid_argument" and "limit and offset arguments" in out["error"]
    assert fake.requests == []


def test_a_dsl_page_word_inside_quotes_is_no_clause():
    mcp, _, _, _ = atlas_tools()
    out = run(mcp, "search_dsl", query='hive_table where name = "limit 10"')
    assert "error" not in out


def test_the_failures_name_the_next_step():
    """not_found and invalid_argument come with a hint where one helps."""
    missing = error(404, "ATLAS-404-00-007")
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/entity/uniqueAttribute/type/hive_table": missing}))
    out = run(mcp, "get_entity_by_name", type_name="hive_table", qualified_name="nope@cm")
    assert out["kind"] == "not_found" and "search_entities" in out["hint"]
    assert "list_types" in run(mcp, "get_type", name="nope")["hint"]
    out = run(mcp, "describe_catalog_table", table="hive.sales.nope")
    assert "search_entities" in out["hint"]
    assert "hint" not in run(mcp, "get_entity", guid="")


# the lineage, nearest first


def test_the_lineage_keeps_the_nearest_entities_first():
    """A chain root <- a <- b <- c with c listed first by Atlas: a bound of 3 keeps root, a,
    b; an entity no relation reaches comes last."""
    nodes = {g: header(g, "t", g, g) for g in ("c", "b", "a", "root", "alone")}
    relations = [
        {"fromEntityId": "c", "toEntityId": "b"},
        {"fromEntityId": "b", "toEntityId": "a"},
        {"fromEntityId": "a", "toEntityId": "root"},
        {"fromEntityId": "a", "toEntityId": "ghost"},
    ]
    doc = {"guidEntityMap": nodes, "relations": relations}
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/lineage/root": doc}), lineage_max_entities=3)
    out = run(mcp, "get_lineage", guid="root")
    assert [e["guid"] for e in out["entities"]] == ["root", "a", "b"]
    assert out["entities_cut"] == 2
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/lineage/root": doc}))
    out = run(mcp, "get_lineage", guid="root")
    assert [e["guid"] for e in out["entities"]] == ["root", "a", "b", "c", "alone"]


# the audit: the target, the requests


def test_the_target_is_audited_even_when_atlas_refuses():
    fake = FakeAtlas({f"/v2/entity/guid/{TABLE_GUID}": error(403, "ATLAS-403-00-001")})
    mcp, audit, _, _ = atlas_tools(fake)
    assert run(mcp, "get_entity", guid=TABLE_GUID)["kind"] == "permission"
    assert audit.events[-1].entities == (TABLE_GUID,)
    assert audit.events[-1].atlas_requests == 1
    assert audit.events[-1].as_dict()["atlas_requests"] == 1


def test_a_call_that_sent_nothing_has_no_request_count():
    mcp, audit, _, _ = atlas_tools()
    run(mcp, "get_entity", guid="")
    assert "atlas_requests" not in audit.events[-1].as_dict()


# settings: a proxy carries plain http over the network


def test_plain_http_through_a_proxy_leaves_the_host():
    assert _plain("http://localhost:21000", proxied=True)
    assert not _plain("http://localhost:21000")
    assert not _plain("https://atlas.example", proxied=True)
    env = {
        "ATLAS_IDENTITY_MODE": "service",
        "ATLAS_URL": "http://localhost:21000",
        "ATLAS_USER": "svc",
        "ATLAS_PASSWORD": "pw",
        "ATLAS_PROXY": "http://proxy.example:3128",
    }
    with pytest.raises(ValueError, match="is not https"):
        read_settings(env)


# the client: doAs after a redirect, failovers, the outage said once


def test_a_redirect_with_its_own_query_keeps_the_doas():
    seen: list[httpx.URL] = []

    def handler(request):
        seen.append(request.url)
        if request.url.host == "atlas-a.example":
            target = request.url.copy_with(host="atlas-b.example", query=b"q=x")
            return httpx.Response(302, headers={"location": str(target)})
        return httpx.Response(200, json={})

    client = AtlasClient(
        settings(ATLAS_URL="https://atlas-a.example:21443,https://atlas-b.example:21443"),
        transport=transport(handler),
    )
    asyncio.run(client.get("/v2/x", {"q": "x"}, credentials=Credentials(do_as="bob")))
    assert seen[-1].params.multi_items() == [("q", "x"), ("doAs", "bob")]


def test_a_failover_is_counted():
    def handler(request):
        if request.url.host == "atlas-a.example":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={})

    metrics = Metrics()
    client = AtlasClient(
        settings(ATLAS_URL="https://atlas-a.example:21443,https://atlas-b.example:21443"),
        transport=transport(handler),
        failover=metrics.failed_over,
    )
    asyncio.run(client.get("/v2/x", credentials=Credentials()))
    assert _val(metrics, "mcp_atlas_failovers_total") == 1


def test_an_outage_is_said_again_after_a_while_with_what_was_not_said(monkeypatch, caplog):
    now = [0.0]
    monkeypatch.setattr(client_module.time, "monotonic", lambda: now[0])

    def handler(request):
        return httpx.Response(503)

    client = AtlasClient(settings(), transport=transport(handler))

    async def calls():
        for _ in range(3):
            with pytest.raises(Exception):
                await client.get("/v2/x", credentials=Credentials())

    with caplog.at_level(logging.WARNING):
        asyncio.run(calls())
        now[0] = client_module.UNREACHABLE_LOG_SECONDS
        asyncio.run(calls())
    said = [r.getMessage() for r in caplog.records if "unreachable" in r.getMessage()]
    assert said == ["atlas unreachable", "atlas unreachable (2 more since the last warning)"]


# spnego: the challenge read


def test_a_challenge_of_another_scheme_is_none():
    assert _challenge(httpx.Response(401, headers={"www-authenticate": "Basic realm=x"})) is None
    assert _challenge(httpx.Response(401)) is None
    assert _challenge(httpx.Response(401, headers={"www-authenticate": "Negotiate abc"})) == "abc"


# the token exchange: counted, its secret file followed


def test_the_tokens_are_counted_by_how_they_were_had():
    metrics = Metrics()
    exchange = TokenExchange(_cfg(), post=_IdP(), observe=metrics.token_exchanged)
    exchange.token_for("alice")
    exchange.token_for("alice")
    refused = TokenExchange(
        _cfg(),
        post=_IdP(status=400, body={"error": "invalid_grant"}),
        observe=metrics.token_exchanged,
    )
    with pytest.raises(PermissionError):
        refused.token_for("bob")

    def broken(*args, **kwargs):
        raise httpx.ConnectError("down")

    with pytest.raises(Exception):
        TokenExchange(_cfg(), post=broken, observe=metrics.token_exchanged).token_for("carol")
    for result, count in (("exchanged", 1), ("cached", 1), ("refused", 1), ("failed", 1)):
        assert _val(metrics, "mcp_atlas_token_exchanges_total", result=result) == count, result


def test_the_client_secret_file_is_read_again_when_rotated(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("first\n")
    idp = _IdP()
    exchange = TokenExchange(_cfg(token_exchange_client_secret_file=str(secret)), post=idp)
    exchange.token_for("alice")
    secret.write_text("rotated!\n")
    exchange.token_for("bob")
    assert exchange._client_secret() == "rotated!"
    gone = TokenExchange(_cfg(token_exchange_client_secret_file=str(tmp_path / "none")))
    assert gone._client_secret() == "s3cret", "a file never read: the configured value"
    empty = tmp_path / "empty"
    empty.write_text("")
    assert TokenExchange(_cfg(token_exchange_client_secret_file=str(empty)))._client_secret() == (
        "s3cret"
    )
    secret.write_bytes(b"\xff\xfe")
    fresh = TokenExchange(_cfg(token_exchange_client_secret_file=str(secret)))
    assert fresh._client_secret() == "s3cret", "a file that cannot be decoded"


# metrics: the answers cut


def test_the_answers_cut_are_counted_by_tool_and_reason():
    m = Metrics()
    m.known_tools(["search_entities"])
    m.audited(
        {
            "event": "tool_call",
            "tool": "search_entities",
            "truncated": True,
            "truncated_reason": "bytes",
        }
    )
    m.audited({"event": "tool_call", "tool": "search_entities", "truncated": True})
    m.audited({"event": "tool_call", "tool": "search_entities", "truncated": False})
    assert (
        _val(m, "mcp_atlas_tool_answers_truncated_total", tool="search_entities", reason="bytes")
        == 1
    )
    assert (
        _val(m, "mcp_atlas_tool_answers_truncated_total", tool="search_entities", reason="limit")
        == 1
    )


# annotations: a tool that writes says so


def test_a_tool_that_writes_states_its_annotations():
    registered = {}

    class MCP:
        def tool(self, **kwargs):
            def deco(fn):
                registered[fn.__name__] = kwargs["annotations"]
                return fn

            return deco

    registrar = Registrar(
        MCP(), audit=None, call_timeout_seconds=0, audit_max_names=10, identity_mode="service"
    )

    @registrar.tool("Delete", read_only=False, destructive=True, idempotent=False)
    async def delete() -> str:
        """Delete."""
        return "{}"

    @registrar.tool("Read", destructive=True)
    async def read() -> str:
        """Read."""
        return "{}"

    hints = registered["delete"]
    assert (hints.read_only_hint, hints.destructive_hint, hints.idempotent_hint) == (
        False,
        True,
        False,
    )
    assert registered["read"].destructive_hint is False, "a read-only tool destroys nothing"


def test_a_filtered_list_cut_gives_no_hint_and_a_page_too_large_no_offset():
    """name_contains given: no hint to give it; an answer no cut can fit: too_large, with
    no next page."""
    mcp, _, _, _ = atlas_tools(max_relations=1)
    out = run(mcp, "list_types", name_contains="hive")
    assert out["types_cut"] == 1 and "hint" not in out
    mcp, _, _, _ = atlas_tools(max_result_bytes=10)
    out = run(mcp, "list_types")
    assert out["kind"] == "too_large" and "next_offset" not in out
