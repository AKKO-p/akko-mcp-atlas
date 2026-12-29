"""Right answers where Atlas's own mislead: the columns of a type that defines ``columns``
twice (an Iceberg table that extends a Hive one), the tables of a database, a qualified name
given as a text, the comments a search leaves out, a DSL query Atlas fails to run."""

import json

import httpx
import pytest

from akko_mcp_atlas import tools as tools_module
from tests.atlas_double import FakeAtlas, error, header, paged
from tests.tool_doubles import atlas_tools

TABLE = "1cebe1c0-0000-4000-8000-000000000001"
LABEL = "__iceberg_table.columns"
TYPEDEF = "/v2/types/typedef/name/"
BY_NAME = "/v2/entity/uniqueAttribute/type/"
BOTH = '{"hive": "cm", "lake": "cm"}'
NO_TYPE_READ = error(403, "ATLAS-403-00-001")


def run(mcp, tool, /, **args):
    """Call the tool ``tool`` and read its JSON answer."""
    return json.loads(mcp.tools[tool](**args))


def column(position, **more):
    """A column's header, as a relationship search answers it."""
    out = header(f"col-{position}", "iceberg_column", f"lake.t.c{position}@cm", f"c{position}")
    out["attributes"].update(type="bigint", position=position, comment=f"column {position}")
    return {**out, **more}


def iceberg(columns, own=LABEL):
    """An Atlas that holds the Iceberg table ``lake.t``: its answer has no column, since Atlas
    read the inherited relationship; ``columns`` hang on the type's own."""
    entity = {
        "typeName": "iceberg_table",
        "guid": TABLE,
        "status": "ACTIVE",
        "attributes": {
            "qualifiedName": "lake.t@cm",
            "name": "t",
            "comment": "Orders",
            "columns": [],
        },
        "relationshipAttributes": {"columns": []},
    }

    def related(request):
        asked = request.url.params
        assert asked["guid"] == TABLE and asked["excludeDeletedEntities"] == "true"
        found = columns if asked["relation"] == own else []
        page = paged(found)(request)
        return httpx.Response(200, json={"entities": page.json()})

    definition = {
        "category": "ENTITY",
        "name": "iceberg_table",
        "relationshipAttributeDefs": [
            {"name": "db", "relationshipTypeName": "hive_table_db"},
            {"name": "columns", "relationshipTypeName": "hive_table_columns"},
            {"name": "columns", "relationshipTypeName": "iceberg_table_columns"},
        ],
    }
    return {
        BY_NAME + "iceberg_table": {"entity": entity, "referredEntities": {}},
        BY_NAME + "hive_table": {"entity": entity, "referredEntities": {}},
        f"/v2/entity/guid/{TABLE}": {"entity": entity, "referredEntities": {}},
        TYPEDEF + "iceberg_table": definition,
        TYPEDEF + "iceberg_table_columns": {"relationshipLabel": own if own == LABEL else None},
        TYPEDEF + "hive_table_columns": {"relationshipLabel": "__hive_table.columns"},
        "/v2/search/relationship": related,
    }


def describe(routes):
    """describe_catalog_table on ``routes``, and the fake Atlas it asked."""
    fake = FakeAtlas(routes)
    mcp, _, _, _ = atlas_tools(fake, env={"ATLAS_CLUSTERS": BOTH})
    return run(mcp, "describe_catalog_table", table="lake.lake.t"), fake, mcp


@pytest.mark.parametrize("own", [LABEL, "r:iceberg_table_columns"])
def test_the_columns_of_an_iceberg_table_are_read_by_its_own_relationship(own):
    """In their position, with their classifications; the label is the one of the type
    definition, or Atlas's default one."""
    pii = [{"typeName": "PII", "entityGuid": "col-0"}]
    out, fake, mcp = describe(iceberg([column(1), column(0, classifications=pii)], own))
    assert [c["name"] for c in out["columns"]] == ["c0", "c1"]
    assert out["columns"][0] == {
        "name": "c0",
        "type": "bigint",
        "description": "column 0",
        "guid": "col-0",
        "classifications": [{"name": "PII"}],
    }
    assert "hint" not in out
    asked = len(fake.requests)
    run(mcp, "describe_catalog_table", table="lake.lake.t")
    assert len(fake.requests) == asked + 2, "the type definitions are kept"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_entity", {"guid": TABLE}),
        ("get_entity_by_name", {"type_name": "iceberg_table", "qualified_name": "lake.t@cm"}),
    ],
)
def test_an_entity_read_directly_has_its_columns_too(tool, args):
    """The relation ``columns``, by name and GUID."""
    mcp, _, _, _ = atlas_tools(FakeAtlas(iceberg([column(0)])))
    out = run(mcp, tool, **args)
    assert out["relations"]["columns"] == [
        {"guid": "col-0", "type": "iceberg_column", "name": "c0"}
    ]


def test_a_table_wider_than_a_page_is_read_whole_without_the_hidden_columns():
    """More columns than one relationship page holds; a header Atlas scrubbed (GUID -1: hidden
    from the caller) is left out."""
    columns = [column(i) for i in range(501)] + [column(501, guid="-1")]
    out, _, _ = describe(iceberg(columns))
    assert len(out["columns"]) + out["columns_cut"] == 501


def test_the_columns_read_are_bounded(monkeypatch):
    """An answer that never ends is not read for ever."""
    monkeypatch.setattr(tools_module, "MAX_ITEMS", 500)
    out, _, _ = describe(iceberg([column(i) for i in range(600)]))
    assert len(out["columns"]) + out["columns_cut"] == 500


@pytest.mark.parametrize(
    "routes",
    [
        {},
        {"/v2/search/relationship": error(403, "ATLAS-403-00-001")},
        {TYPEDEF + "iceberg_table": error(404, "ATLAS-404-00-001")},
        {TYPEDEF + "iceberg_table": {"relationshipAttributeDefs": [{"name": "columns"}]}},
        {TYPEDEF + "iceberg_table": NO_TYPE_READ},
        {TYPEDEF + "iceberg_table": NO_TYPE_READ, "/v2/search/dsl": NO_TYPE_READ},
    ],
)
def test_a_table_without_columns_says_what_to_try(routes):
    """No column found, or none that may be read: the table is answered, with a hint that this
    is not a fact, never an error."""
    out, _, _ = describe({**iceberg([]), **routes})
    assert out["guid"] == TABLE and "columns" not in out
    assert "does not mean it has none" in out["hint"]


def without_type_read(columns):
    """An Atlas that refuses the type definitions to the caller, and finds ``columns`` by DSL."""

    def dsl(request):
        text = request.url.params["query"]
        if not text.startswith("iceberg_column"):
            return {}
        assert 'qualifiedName like "lake[.]t[.]*@cm"' in text
        at = int(request.url.params["offset"])
        bare = [
            {**c, "attributes": {"qualifiedName": f"lake.t.{c['displayText']}@cm"}} for c in columns
        ]
        return {"entities": bare[at : at + int(request.url.params["limit"])]}

    def bulk(request):
        asked = request.url.params.get_list("guid")
        return {"entities": [c for c in columns if c["guid"] in asked]}

    return {
        **iceberg([]),
        TYPEDEF + "iceberg_table": NO_TYPE_READ,
        "/v2/search/dsl": dsl,
        "/v2/entity/bulk": bulk,
    }


def test_the_columns_are_found_by_name_without_the_right_to_read_types():
    """An account that may read the entities and not the type definitions has the same answer."""
    pii = [{"typeName": "PII", "entityGuid": "col-0"}]
    columns = [column(1), column(0, classifications=pii)]
    out, _, mcp = describe(without_type_read(columns))
    assert out == describe(iceberg(columns))[0] and len(out["columns"]) == 2
    related = run(mcp, "get_entity", guid=TABLE)["relations"]["columns"]
    assert sorted(c["name"] for c in related) == ["c0", "c1"]


def test_a_table_too_wide_to_be_read_by_name_says_so(monkeypatch):
    """Its columns would take too many requests: a hint, never a part of them."""
    monkeypatch.setattr(tools_module, "_COLUMNS_READ", 1)
    out, _, mcp = describe(without_type_read([column(0), column(1)]))
    assert "columns" not in out and "does not mean it has none" in out["hint"]
    assert "does not mean it has none" in run(mcp, "get_entity", guid=TABLE)["hint"]


@pytest.mark.parametrize(
    "change",
    [
        {"attributes": {}},
        {"attributes": {"qualifiedName": "lake.t"}},
        {"attributes": {"qualifiedName": 'lake.t"@cm'}},
        {"typeName": "kafka_topic"},
    ],
)
def test_no_column_is_looked_for_by_a_name_that_is_not_one_of_a_table(change):
    """Nothing that could leave the quotes of the query, nor another entity."""
    routes = without_type_read([column(0)])
    routes[f"/v2/entity/guid/{TABLE}"]["entity"].update(change)
    routes[TYPEDEF + "kafka_topic"] = NO_TYPE_READ
    fake = FakeAtlas(routes)
    mcp, _, _, _ = atlas_tools(fake)
    assert run(mcp, "get_entity", guid=TABLE)["guid"] == TABLE
    assert not any(r.url.path.endswith("/dsl") for r in fake.requests)


def test_a_database_read_as_an_entity_says_its_tables_may_be_a_part():
    """Atlas reads one of the two relationships "tables" of hive_db: a list that looks whole."""
    entity = {"guid": TABLE, "typeName": "hive_db", "attributes": {"name": "sales"}}
    entity["relationshipAttributes"] = {
        "tables": [{"guid": "t-1", "typeName": "hive_table", "displayText": "orders"}]
    }
    doc = {"entity": entity, "referredEntities": {}}
    mcp, _, _, _ = atlas_tools(
        FakeAtlas({f"/v2/entity/guid/{TABLE}": doc, BY_NAME + "hive_db": doc})
    )
    for tool, args in (
        ("get_entity", {"guid": TABLE}),
        ("get_entity_by_name", {"type_name": "hive_db", "qualified_name": "sales@cm"}),
    ):
        out = run(mcp, tool, **args)
        assert out["relations"]["tables"][0]["name"] == "orders"
        assert "list_catalog_tables" in out["hint"] and "database" in out["hint"]


def test_the_trino_names_keep_the_catalogs_that_read_the_type():
    """Two catalogs on one cluster: each table under the catalog of its type only."""
    types = '{"hive": ["hive_table"], "lake": ["iceberg_table"]}'
    env = {"ATLAS_CLUSTERS": BOTH, "ATLAS_CATALOG_TABLE_TYPES": types}
    _, _, _, tools = atlas_tools(env=env)
    assert tools.trino_names("iceberg_table", "s.t@cm") == ["lake.s.t"]
    assert tools.trino_names("hive_table", "s.t@cm") == ["hive.s.t"]


@pytest.mark.parametrize(
    ("args", "dsl"),
    [
        (
            {"database": "Sales"},
            'Asset where (__typeName = "hive_table" or __typeName = "iceberg_table") and '
            'qualifiedName like "sales[.]*" and __state = "ACTIVE" orderby name',
        ),
        (
            {"database": "sales", "classification": "PII"},
            'Asset isa PII where (__typeName = "hive_table" or __typeName = "iceberg_table") and '
            'qualifiedName like "sales[.]*" and __state = "ACTIVE" orderby name',
        ),
        (
            {
                "database": "sales",
                "type_name": "hive_column",
                "classification": "PII",
                "query": "*Mail",
                "include_deleted": True,
            },
            'hive_column isa PII where qualifiedName like "sales[.]*" and '
            '(name like "*Mail*" or name like "*mail*") orderby name',
        ),
    ],
)
def test_a_database_is_asked_by_qualified_name(args, dsl):
    """One DSL query, paged as any search."""
    mcp, _, fake, _ = atlas_tools()
    out = run(mcp, "search_entities", limit=1, offset=2, **args)
    assert out["count"] == 1 and out["next_offset"] == 3
    request = fake.requests[0]
    assert request.url.path == "/api/atlas/v2/search/dsl"
    assert dict(request.url.params) == {"query": dsl, "limit": "1", "offset": "2"}


@pytest.mark.parametrize(
    "args",
    [
        {"database": 'a" or 1'},
        {"database": "a.b"},
        {"database": "a", "query": 'x" or name like "*'},
        {"database": "a", "query": "x\\"},
        {"database": "a", "type_name": "hive table"},
        {"database": "a", "classification": "P I I"},
        {"database": "a", "term": 't" or name like "*'},
    ],
)
def test_no_argument_leaves_its_place_in_the_query_of_a_database(args):
    """Refused before Atlas is asked."""
    mcp, _, fake, _ = atlas_tools()
    assert run(mcp, "search_entities", **args)["kind"] == "invalid_argument"
    assert fake.requests == []


@pytest.mark.parametrize(
    ("query", "sent"),
    [
        ("sales.orders@primary", "sales.orders"),
        ("sales.*@primary orders", "sales.* orders"),
        ("@primary", "@primary"),
        ("orders", "orders"),
    ],
)
def test_the_cluster_of_a_qualified_name_is_left_out_of_a_text(query, sent):
    """Atlas's index splits a text at @, and then matches everything or nothing."""
    mcp, _, fake, _ = atlas_tools()
    run(mcp, "search_entities", query=query)
    assert fake.requests[0].url.params["query"] == sent


def search(headers, bulk):
    """search_entities on ``headers``, with ``bulk`` as the answer to their comments."""
    fake = FakeAtlas({"/v2/search/basic": {"entities": headers}, "/v2/entity/bulk": bulk})
    mcp, _, _, _ = atlas_tools(fake)
    return run(mcp, "search_entities", query="t", limit=100)["entities"], fake


def test_a_search_answers_the_comments_of_tables_and_columns():
    """Read together, for those without a description only; never one request for each."""
    told = header("g2", "hive_table", "s.told@cm", "told", description="Told")
    others = [header("g3", "hive_db", "s@cm", "s"), header("-1", "hive_table", "", "")]
    bulk = {
        "entities": [
            {"guid": "g0", "attributes": {"comment": "Orders"}},
            {"guid": "g1", "attributes": {"comment": "Buyer", "userDescription": "Who buys"}},
        ]
    }
    headers = [
        header("g0", "iceberg_table", "s.t@cm", "t"),
        header("g1", "hive_column", "s.t.c@cm", "c"),
    ]
    found, fake = search([*headers, told, *others], bulk)
    assert [e.get("description") for e in found] == ["Orders", "Who buys", "Told", None, None]
    assert len(fake.requests) == 2
    assert fake.last().url.params.get_list("guid") == ["g0", "g1"]
    assert fake.last().url.params["ignoreRelationships"] == "true"


def test_a_long_page_reads_its_comments_by_parts():
    """Fifty GUIDs a request, so that the URL stays short."""
    _, fake = search([header(f"g{i}", "hive_table", f"s.t{i}@cm", f"t{i}") for i in range(60)], {})
    assert [len(r.url.params.get_list("guid")) for r in fake.requests[1:]] == [50, 10]


def test_comments_that_cannot_be_read_do_not_fail_the_search():
    """The entities found are answered as they are."""
    found, _ = search([header("g0", "hive_table", "s.t@cm", "t")], error(403, "ATLAS-403-00-001"))
    assert [e["guid"] for e in found] == ["g0"] and "description" not in found[0]


def test_a_comment_that_differs_from_the_description_stays_an_attribute():
    """The description a user wrote does not hide the comment of the engine."""
    routes = iceberg([])
    mcp, _, _, _ = atlas_tools(FakeAtlas(routes))
    out = run(mcp, "get_entity", guid=TABLE)
    assert out["description"] == "Orders" and "comment" not in out.get("attributes", {})
    routes[f"/v2/entity/guid/{TABLE}"]["entity"]["attributes"]["userDescription"] = "Shop orders"
    out = run(mcp, "get_entity", guid=TABLE)
    assert out["description"] == "Shop orders" and out["attributes"]["comment"] == "Orders"


def test_a_dsl_query_atlas_failed_to_run_says_to_write_it_otherwise():
    """Not "no address answered": the agent would send it again."""
    failed = httpx.Response(
        500,
        content=b"There was an error processing your request. It has been logged (ID 1f).",
        headers={"content-type": "application/json"},
    )
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/search/dsl": failed}))
    out = run(mcp, "search_dsl", query='hive_table where not owner = "etl"')
    assert out["error"] == "atlas failed on the request" and out["kind"] == "unavailable"
    assert "do not send it again" in out["hint"]


@pytest.mark.parametrize(
    ("query", "sent"),
    [
        ('t where qualifiedName like "sales.*"', 't where qualifiedName like "sales[.]*"'),
        ("t where a LIKE 's.t.*@cm'", "t where a LIKE 's[.]t[.]*@cm'"),
        ('t where a like "s[.]*" and b = "x.y"', 't where a like "s[.]*" and b = "x.y"'),
        ('t where a like "s\\.*"', 't where a like "s\\.*"'),
        (
            't where a like "*|x|*" or b like "f(1)?"',
            't where a like "*[|]x[|]*" or b like "f[(]1[)]?"',
        ),
        ('t where a = "like" and b = "like s.*"', 't where a = "like" and b = "like s.*"'),
        ('t where s.name = "x"', 't where s.name = "x"'),
        ('t where a = "été"', 't where a = "été"'),
        ('t where a = "50% été"', 't where a = "50%25 %C3%A9t%C3%A9"'),
        ('t where a = "%41"', 't where a = "%2541"'),
    ],
)
def test_a_query_means_to_atlas_what_it_says(query, sent):
    """Atlas would read a dot as any character: the tables of sales2 in those of sales. Only the
    patterns of like change, never an exact value nor what is already in brackets. It also
    decodes a query twice, and fails on a percent sign."""
    mcp, _, fake, _ = atlas_tools()
    run(mcp, "search_dsl", query=query)
    assert fake.requests[0].url.params["query"] == sent
