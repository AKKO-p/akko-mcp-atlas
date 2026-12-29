"""What a caller may not read is never told by a search or a DSL select, a classification goes
with words, and a table is found by schema.table."""

import dataclasses
import json

import httpx
import pytest

from tests.atlas_double import FakeAtlas, header, selected
from tests.test_grouped_reads import atlas, column, guid, queries_of, table, tools_over
from tests.tool_doubles import atlas_tools

DSL = "/v2/search/dsl"
SECRET = 'hive_column where qualifiedName like "hr[.]*" select name, type'
ICE = {
    "ATLAS_CLUSTERS": '{"ice": "cm", "lake": "cm"}',
    "ATLAS_CATALOG_TABLE_TYPES": '{"ice": ["iceberg_table"], "lake": ["hive_table"]}',
}


def over(fake, env=None, **config):
    """What calls a tool over ``fake`` and reads its JSON."""
    mcp, _, _, _ = atlas_tools(fake, env=ICE if env is None else env, **config)
    return lambda tool, **args: json.loads(mcp.tools[tool](**args))


# A select: only the rows of entities the caller may read.


def test_a_select_keeps_the_rows_of_the_entities_the_caller_may_read():
    """The GUID is asked with each row, checked, and never answered."""
    fake = FakeAtlas({DSL: selected(["name", "type"], [["id", "int"], ["pay", "int"]], ("g1",))})
    out = over(fake)("search_dsl", query=SECRET)
    assert out["columns"] == ["name", "type"] and out["rows"] == [["id", "int"]]
    assert out["not_readable"] == 1 and out["count"] == 1 and "hint" not in out
    assert queries_of(fake) == [
        SECRET + ", __guid",
        'hive_column where __guid = "g0" or __guid = "g1"',
    ]


def test_a_select_of_hidden_entities_only_says_that_access_is_missing():
    """Neither a value nor "nothing matched"."""
    fake = FakeAtlas({DSL: selected(["name"], [["pay"], ["bonus"]], ("g0", "g1"))})
    out = over(fake)("search_dsl", query=SECRET, limit=2)
    assert out["rows"] == [] and out["not_readable"] == 2
    assert "access" in out["hint"] and out["next_offset"] == 2
    assert "pay" not in json.dumps(out)


@pytest.mark.parametrize(
    ("query", "sent"),
    [
        ("hive_table select name", "hive_table select name, __guid"),
        (
            "from hive_table as t SELECT t.name as n  orderby t.name desc",
            "from hive_table as t SELECT t.name as n, __guid  orderby t.name desc",
        ),
        ("hive_table select name, count()", "hive_table select name, count(), __guid"),
        (
            'hive_table where name = "select max(x) orderby" select name',
            'hive_table where name = "select max(x) orderby" select name, __guid',
        ),
        ("hive_table select count()", "hive_table select count()"),
        ("hive_table select count ( ) as n", "hive_table select count ( ) as n"),
        ("hive_table orderby name", "hive_table orderby name"),
        ('hive_table where name = "a select b"', 'hive_table where name = "a select b"'),
    ],
)
def test_the_guid_is_asked_with_every_select_but_a_count(query, sent):
    fake = FakeAtlas({DSL: {}})
    over(fake)("search_dsl", query=query)
    assert queries_of(fake)[0] == sent


@pytest.mark.parametrize(
    "query",
    [
        "hive_table select max(name)",
        "hive_table select name, MIN (createTime)",
        "hive_table select sum(retention)",
        "hive_table groupby (owner) select owner, count()",
        "hive_table groupby(owner) select owner",
    ],
)
def test_a_value_of_many_entities_is_not_served(query):
    """No row of it could be checked: refused before Atlas is asked."""
    fake = FakeAtlas()
    out = over(fake)("search_dsl", query=query)
    assert out["kind"] == "invalid_argument" and "groupby" in out["error"]
    assert fake.requests == []


def test_a_count_is_answered_as_it_is():
    fake = FakeAtlas({DSL: {"attributes": {"name": ["count()"], "values": [[177]]}}})
    out = over(fake)("search_dsl", query="hive_table select count()")
    assert out["rows"] == [[177]] and len(fake.requests) == 1


def test_rows_no_select_asked_for_are_not_answered():
    """Their entities are unknown."""
    fake = FakeAtlas({DSL: {"attributes": {"name": ["name"], "values": [["pay"]]}}})
    out = over(fake)("search_dsl", query="hive_table")
    assert "rows" not in out and out["count"] == 0


def test_a_row_whose_last_cell_is_no_guid_is_left_out():
    """An answer without the GUID asked: nothing is served unchecked."""
    fake = FakeAtlas({DSL: {"attributes": {"name": ["name"], "values": [["a b"], [3], []]}}})
    out = over(fake)("search_dsl", query="`hive table` select name")
    assert out["rows"] == [] and out["not_readable"] == 2 and len(fake.requests) == 1


def test_a_type_that_cannot_be_read_from_the_query_is_checked_as_an_asset():
    fake = FakeAtlas({DSL: selected(["name"], [["a"]])})
    over(fake)("search_dsl", query="`hive_table` select name")
    assert queries_of(fake)[1] == 'Asset where __guid = "g0"'


# A search: what is hidden is counted, never named.


def test_a_hidden_entity_is_counted_not_named():
    """The page goes on after it, by what Atlas answered."""
    hidden = {"guid": "-1", "typeName": "hive_table", "displayText": "salaries", "attributes": {}}
    found = [header("g1", "hive_table", "s.t@cm", "t", description="d"), hidden]
    fake = FakeAtlas({"/v2/search/basic": {"entities": found, "approximateCount": 2}})
    out = over(fake)("search_entities", query="t", limit=10)
    assert [e["guid"] for e in out["entities"]] == ["g1"]
    assert out["not_readable"] == 1 and out["count"] == 1 and "next_offset" not in out
    assert "salaries" not in json.dumps(out)
    assert over(fake)("search_entities", query="t", limit=2)["next_offset"] == 2


def test_a_page_cut_to_fit_goes_on_past_what_was_hidden():
    """next_offset counts the hidden entities before the first one cut."""
    hidden = {"guid": "-1", "typeName": "hive_table", "displayText": "x", "attributes": {}}
    long = [header(f"g{i}", "hive_db", f"s{i}@cm", "n" * 200) for i in range(20)]
    fake = FakeAtlas({"/v2/search/basic": {"entities": [hidden, *long]}})
    out = over(fake, max_result_bytes=2048)("search_entities", query="n", limit=50)
    assert 0 < out["count"] < 20 and out["next_offset"] == out["count"] + 1


# Words and a classification.


def test_words_and_a_classification_are_asked_in_dsl():
    """Atlas's basic search finds nothing with the two."""
    fake = atlas({"hive_column isa PII": [column(1, "t", "email", classificationNames=["PII"])]})
    call, _ = tools_over(fake)
    out = call("search_entities", query="Email", classification="PII", type_name="hive_column")
    assert [e["name"] for e in out["entities"]] == ["email"]
    out = call("search_entities", query="iban", classification="PII")
    assert "hive_column" in out["hint"]
    assert queries_of(fake) == [
        'hive_column isa PII where (name like "*Email*" or name like "*email*") and '
        '__state = "ACTIVE" orderby name',
        'Asset isa PII where name like "*iban*" and __state = "ACTIVE" orderby name',
    ]


# schema.table.


def test_a_table_is_described_by_its_schema_and_name():
    """Whatever its catalog, with its schema in the name or beside it."""
    for args in (
        {"table": "sales.orders"},
        {"table": "orders", "schema": "sales"},
        {"table": "sales.orders", "catalog": "hive"},
    ):
        mcp, _, fake, _ = atlas_tools()
        assert json.loads(mcp.tools["describe_catalog_table"](**args))["name"] == "orders"
        assert dict(fake.last().url.params) == {"attr:qualifiedName": "sales.orders@cm"}


def test_several_tables_are_answered_under_the_catalog_that_reads_them():
    """An Iceberg table asked under the Hive catalog is not named as one Trino could query."""
    ice = {**table(1), "typeName": "iceberg_table"}
    fake = atlas({"hive_table where": [ice, table(2)]})
    out = over(fake)("describe_catalog_tables", tables=["lake.s.t1", "s.t2", "s.no"])
    assert [t["name"] for t in out["tables"]] == ["ice.s.t1", "lake.s.t2"]
    assert out["not_found"] == ["s.no"]


def test_a_schema_is_listed_whole_without_a_catalog():
    """Hive and Iceberg together, each under its own catalog; the schemas by their names."""
    ice = {**table(1), "typeName": "iceberg_table"}
    schema = header(guid(9), "hive_db", "s@cm", "s", description="d")
    fake = atlas({"Asset": [ice, table(2)], "hive_db": [schema]})
    call = over(fake)
    out = call("list_catalog_tables", schema="s")
    assert "catalog" not in out
    assert [t["name"] for t in out["tables"]] == ["ice.s.t1", "lake.s.t2"]
    assert [s["name"] for s in call("list_catalog_tables")["schemas"]] == ["s"]


def test_a_table_of_no_catalog_keeps_its_name():
    """No catalog reads its type: schema.table."""
    env = {
        **ICE,
        "ATLAS_CATALOG_TABLE_TYPES": '{"ice": ["iceberg_table"], "lake": ["iceberg_table"]}',
    }
    out = over(atlas({"Asset": [table(1)]}), env)("list_catalog_tables", schema="s")
    assert [t["name"] for t in out["tables"]] == ["s.t1"]


def test_one_of_several_catalogs_is_never_chosen():
    """Both read the table: its two names stay."""
    env = {"ATLAS_CLUSTERS": ICE["ATLAS_CLUSTERS"]}
    call = over(atlas({"Asset": [table(1)]}), env)
    (item,) = call("list_catalog_tables", schema="s")["tables"]
    assert item["name"] == "s.t1" and item["trino_names"] == ["ice.s.t1", "lake.s.t1"]
    (item,) = call("list_catalog_tables", schema="s", catalog="lake")["tables"]
    assert item["name"] == "lake.s.t1" and "trino_names" not in item


@pytest.mark.parametrize(
    ("clusters", "table_", "told"),
    [
        ('{"ice": "cm", "lake": "cm"}', "hive.s.t", "it has: ice, lake."),
        ('{"ice": "a", "lake": "b"}', "s.t", "one of: ice, lake"),
    ],
)
def test_a_catalog_that_cannot_be_known_is_told_with_those_there_are(clusters, table_, told):
    fake = FakeAtlas()
    out = over(fake, {"ATLAS_CLUSTERS": clusters})("describe_catalog_table", table=table_)
    assert out["kind"] == "invalid_argument" and told in out["error"]
    assert fake.requests == []


def test_without_any_catalog_a_table_is_read_by_its_qualified_name():
    """ATLAS_CLUSTERS unset."""
    mcp, _, fake, tools = atlas_tools()
    tools.settings = dataclasses.replace(tools.settings, clusters={})
    out = json.loads(mcp.tools["describe_catalog_table"](table="s.t"))
    assert "get_entity_by_name" in out["error"] and fake.requests == []


def test_a_readability_check_that_fails_serves_no_row():
    """An error of Atlas between the rows and their check."""
    rows = selected(["name"], [["pay"]])

    def dsl(request):
        failed = "__guid =" in request.url.params["query"]
        return httpx.Response(403, json={"errorCode": "ATLAS-403"}) if failed else rows(request)

    out = over(FakeAtlas({DSL: dsl}))("search_dsl", query="hive_table select name")
    assert out["kind"] == "permission" and "pay" not in json.dumps(out)


# The guard reads a query as Atlas does: a backslash escapes nothing, a comment is not read.


@pytest.mark.parametrize(
    "query",
    [
        'hive_table /*"*/ select name, owner /*"*/ --select count()',
        "hive_table where name != 'a\\' select name, owner orderby name --' select count()",
        "hive_table select name, max/**/(name)",
        'hive_table select /*"*/ max(name), /*"*/ name',
        "hive_table group/**/by(owner) select owner, count()",
        "hive_table select name --",
        'hive_table where name = "a select name',
    ],
)
def test_a_query_that_hides_its_select_is_refused(query):
    """A comment or an open quote would let Atlas read another query than the one checked."""
    fake = FakeAtlas({DSL: selected(["name", "owner"], [["pay", "hr"]], ())})
    out = over(fake)("search_dsl", query=query)
    assert out["kind"] == "invalid_argument" and "pay" not in json.dumps(out)
    assert fake.requests == []


@pytest.mark.parametrize(
    ("query", "sent"),
    [
        (
            'hive_table where name = "a -- /* b" select name',
            'hive_table where name = "a -- /* b" select name, __guid',
        ),
        (
            "hive_table where name = 'it\"s' select name",
            "hive_table where name = 'it\"s' select name, __guid",
        ),
        (
            'hive_table where name = "a\\" select name',
            'hive_table where name = "a\\" select name, __guid',
        ),
        (
            'hive_table where name = "a"select name',
            'hive_table where name = "a"select name, __guid',
        ),
    ],
)
def test_what_a_quoted_text_holds_is_not_refused(query, sent):
    fake = FakeAtlas({DSL: {}})
    over(fake)("search_dsl", query=query)
    assert queries_of(fake)[0] == sent


def test_an_aggregate_against_a_quoted_text_is_refused():
    fake = FakeAtlas()
    query = 'hive_table where owner = "a"groupby(owner) select owner, count()'
    assert over(fake)("search_dsl", query=query)["kind"] == "invalid_argument"
    assert fake.requests == []
