"""The tools that read many things in one call: the tables of a schema, several tables with
their columns, several entities; and the guidance that tells an agent to use them."""

import json

import httpx
import pytest

from akko_mcp_atlas import tools as tools_module
from akko_mcp_atlas.server import guidance_for
from tests.atlas_double import FakeAtlas, error, header
from tests.tool_doubles import atlas_tools, core_config

DSL = "/v2/search/dsl"
BULK = "/v2/entity/bulk"
ENV = {
    "ATLAS_CLUSTERS": '{"hive": "cm", "lake": "cm"}',
    "ATLAS_CATALOG_TABLE_TYPES": '{"hive": ["hive_table"]}',
}
UNKNOWN_TYPE = error(400, "ATLAS-400-00-059", "Unknown type")


def guid(n):
    """The GUID number ``n``."""
    return f"aaaaaaaa-0000-4000-8000-{n:012d}"


def table(n, name="", **more):
    """The header of a table of the schema ``s``."""
    name = name or f"t{n}"
    text = {"description": more.pop("description")} if "description" in more else {}
    return {**header(guid(n), "hive_table", f"s.{name}@cm", name, owner="etl", **text), **more}


def column(n, of, name, **more):
    """The header of a column of ``s.<of>``."""
    return {**header(guid(n), "hive_column", f"s.{of}.{name}@cm", name), **more}


def atlas(queries, attributes=None, missing=(), refusal=None):
    """An Atlas that answers a DSL query by the first key of ``queries`` its text starts with
    (paged, or as given), and a bulk read by ``attributes``: refused whole when it asks one of
    ``missing``."""

    def dsl(request):
        text, at = request.url.params["query"], int(request.url.params["offset"])
        for start, found in queries.items():
            if text.startswith(start):
                if isinstance(found, httpx.Response):
                    return found
                return {"entities": found[at : at + int(request.url.params["limit"])]}
        return {}

    def bulk(request):
        asked = request.url.params.get_list("guid")
        if set(asked) & set(missing):
            return refusal or error(404, "ATLAS-404-00-005")
        found = [
            {"guid": g, "typeName": "hive_table", "attributes": (attributes or {}).get(g, {})}
            for g in asked
        ]
        return {"entities": found}

    return FakeAtlas({DSL: dsl, BULK: bulk})


def tools_over(fake, **config):
    """The tools over ``fake``, and what calls one and reads its JSON."""
    mcp, audit, _, _ = atlas_tools(fake, env=ENV, **config)
    return (lambda tool, **args: json.loads(mcp.tools[tool](**args))), audit


def queries_of(fake):
    """The DSL queries ``fake`` received."""
    return [r.url.params["query"] for r in fake.requests if r.url.path.endswith("/dsl")]


# list_catalog_tables


def test_the_tables_of_a_schema_come_in_one_call_with_their_comments():
    """Two requests to Atlas; what repeats on each table is left out."""
    found = [table(1, classificationNames=["PII"]), table(2)]
    fake = atlas({"Asset": found}, {guid(1): {"comment": "Orders"}})
    call, audit = tools_over(fake)
    out = call("list_catalog_tables", catalog="Hive", schema="S")
    assert out == {
        "catalog": "hive",
        "tables": [
            {
                "guid": guid(1),
                "type": "hive_table",
                "name": "hive.s.t1",
                "description": "Orders",
                "owner": "etl",
                "classifications": ["PII"],
            },
            {"guid": guid(2), "type": "hive_table", "name": "hive.s.t2", "owner": "etl"},
        ],
        "count": 2,
    }
    assert len(fake.requests) == 2 and all(r.method == "GET" for r in fake.requests)


@pytest.mark.parametrize(
    ("catalog", "start"),
    [
        ("hive", 'Asset where (__typeName = "hive_table") and qualifiedName like "s[.]*@cm"'),
        (
            "lake",
            'Asset where (__typeName = "hive_table" or __typeName = "iceberg_table") and '
            'qualifiedName like "s[.]*@cm"',
        ),
    ],
)
def test_a_catalog_of_one_type_lists_that_type_only(catalog, start):
    """ATLAS_CATALOG_TABLE_TYPES keeps the others out; without it, ATLAS_TABLE_TYPES."""
    fake = atlas({})
    call, _ = tools_over(fake)
    call("list_catalog_tables", catalog=catalog, schema="s", name_contains="ord")
    (asked,) = queries_of(fake)
    assert asked.startswith(start) and "ord" in asked


def test_a_table_of_another_schema_is_never_named_in_this_one():
    """Were Atlas to answer the tables of s2 for s, they would get names Trino does not have."""
    other = header(guid(2), "hive_table", "s2.t2@cm", "t2")
    call, _ = tools_over(atlas({"Asset": [table(1), other]}))
    out = call("list_catalog_tables", catalog="hive", schema="s")
    assert [t["name"] for t in out["tables"]] == ["hive.s.t1"]


def test_without_a_schema_the_schemas_are_listed():
    """By their Trino names."""
    fake = atlas({"hive_db": [header(guid(9), "hive_db", "s@cm", "s", description="Sales")]})
    call, _ = tools_over(fake)
    out = call("list_catalog_tables", catalog="hive")
    assert [s["name"] for s in out["schemas"]] == ["hive.s"] and out["count"] == 1
    assert '"*@cm"' in queries_of(fake)[0]


def test_a_long_schema_is_read_by_pages_without_the_hidden_tables():
    """A hidden table (GUID -1) is left out, and the next page starts after it."""
    found = [table(1), table(2, guid="-1"), table(3), table(4)]
    call, _ = tools_over(atlas({"Asset": found}))
    first = call("list_catalog_tables", catalog="hive", schema="s", limit=3)
    assert [t["name"] for t in first["tables"]] == ["hive.s.t1", "hive.s.t3"]
    assert first["next_offset"] == 3
    last = call("list_catalog_tables", catalog="hive", schema="s", limit=3, offset=3)
    assert last["count"] == 1 and "next_offset" not in last


def test_a_page_cut_to_its_bytes_starts_the_next_where_it_stopped():
    """No table is lost between two pages, a hidden one before the cut included."""
    found = [table(0, guid="-1"), *(table(n, description="d" * 180) for n in range(1, 40))]
    call, _ = tools_over(atlas({"Asset": found}), max_result_bytes=4096)
    names, offset = [], 0
    while offset is not None:
        out = call("list_catalog_tables", catalog="hive", schema="s", offset=offset)
        names += [t["name"] for t in out["tables"]]
        offset = out.get("next_offset")
    assert names == [f"hive.s.t{n}" for n in range(1, 40)]


def test_an_empty_schema_says_what_to_check():
    """Rather than an empty list alone, which an agent asks again."""
    call, _ = tools_over(atlas({}))
    out = call("list_catalog_tables", catalog="hive", schema="nope")
    assert out["tables"] == [] and "without" in out["hint"]


@pytest.mark.parametrize(
    "args",
    [
        {"catalog": "other"},
        {"catalog": "hive", "schema": 's" or name = "x'},
        {"catalog": "hive", "schema": "s*"},
        {"catalog": "hive", "schema": "s", "name_contains": 'x" or "'},
    ],
)
def test_a_list_atlas_is_never_asked(args):
    """An unknown catalog, a text that would leave its quotes."""
    fake = atlas({})
    call, _ = tools_over(fake)
    assert call("list_catalog_tables", **args)["kind"] == "invalid_argument"
    assert fake.requests == []


def test_a_page_too_small_for_one_table_is_an_error(monkeypatch):
    """The answer of `bounded`, given as it is."""
    refused = {"error": "too large", "kind": "too_large"}
    monkeypatch.setattr(tools_module, "bounded", lambda *a: dict(refused))
    call, _ = tools_over(atlas({"Asset": [table(1)], "hive_table": [table(1)]}))
    assert call("list_catalog_tables", catalog="hive", schema="s") == refused
    assert call("describe_catalog_tables", tables=["hive.s.t1"]) == refused
    assert call("get_entities", guids=[guid(1)]) == refused


# describe_catalog_tables


def test_several_tables_come_with_their_columns():
    """In the order asked, the columns in their position; an absent table is named."""
    fake = atlas(
        {
            "hive_table": [table(1), table(2)],
            "hive_column": [
                column(11, "t1", "b", classificationNames=["PII"]),
                column(12, "t1", "a"),
                column(13, "t1", "z"),
                column(21, "t2", "c"),
                column(31, "other", "x"),
            ],
        },
        {
            guid(11): {"name": "b", "type": "string", "position": 1, "comment": "Mail"},
            guid(12): {"name": "a", "type": "int", "position": 0},
            guid(13): {"name": "z", "type": "int"},
            guid(21): {"name": "c", "type": "date", "position": 0},
        },
    )
    call, _ = tools_over(fake)
    out = call("describe_catalog_tables", tables=["t2", "T1", "gone"], catalog="hive", schema="s")
    assert [t["name"] for t in out["tables"]] == ["hive.s.t2", "hive.s.t1"]
    assert out["tables"][1]["columns"] == [
        {"name": "a", "type": "int"},
        {"name": "b", "type": "string", "description": "Mail", "classifications": ["PII"]},
        {"name": "z", "type": "int"},
    ]
    assert out["not_found"] == ["hive.s.gone"] and "tables_left" not in out and "hint" not in out


def test_the_columns_of_another_type_are_asked_when_the_first_has_none():
    """iceberg_column that does not extend hive_column; a type Atlas lacks is passed over."""
    fake = atlas(
        {
            "hive_table": [table(1)],
            "hive_column": UNKNOWN_TYPE,
            "iceberg_column": [column(11, "t1", "a")],
        },
        {guid(11): {"name": "a", "type": "int"}},
    )
    call, _ = tools_over(fake)
    out = call("describe_catalog_tables", tables=["hive.s.t1"])
    assert out["tables"][0]["columns"] == [{"name": "a", "type": "int"}]


def test_a_table_without_columns_says_where_to_look():
    """The hint names the tool that reads the relationship."""
    call, _ = tools_over(atlas({"hive_table": [table(1)]}))
    out = call("describe_catalog_tables", tables=["hive.s.t1"])
    assert "describe_catalog_table" in out["hint"]


def test_the_tables_past_the_bound_are_left_for_the_next_call(monkeypatch):
    """Past the tables of a call, past the columns it reads, past its bytes."""
    monkeypatch.setattr(tools_module, "_TABLES", 3)
    monkeypatch.setattr(tools_module, "_COLUMNS_READ", 2)
    cols = [
        column(10 * t + c, f"t{t}", f"c{c}") for t, k in ((1, 1), (2, 3), (3, 2)) for c in range(k)
    ]
    fake = atlas({"hive_table": [table(1), table(2), table(3)], "hive_column": cols})
    call, _ = tools_over(fake)
    out = call("describe_catalog_tables", tables=[f"hive.s.t{n}" for n in range(1, 5)])
    assert [t["name"] for t in out["tables"]] == ["hive.s.t1", "hive.s.t2"]
    assert out["tables"][1]["columns_cut"] == 3 and "columns" not in out["tables"][1]
    assert out["tables_left"] == ["hive.s.t3", "hive.s.t4"]


def test_the_tables_that_do_not_fit_the_answer_are_left_too():
    """Every table is in one answer or named as left."""
    found = [table(n, description="d" * 190) for n in range(1, 20)]
    call, _ = tools_over(atlas({"hive_table": found}), max_result_bytes=4096)
    names = [f"hive.s.t{n}" for n in range(1, 20)]
    out = call("describe_catalog_tables", tables=names)
    assert [t["name"] for t in out["tables"]] + out["tables_left"] == names


def test_columns_are_paged_and_never_passed_for_the_whole(monkeypatch):
    """More columns than a page are read; more than the bound is an error, not a part."""
    monkeypatch.setattr(tools_module, "_COLUMNS_PAGE", 2)
    cols = [column(10 + n, "t1", f"c{n}") for n in range(3)]
    fake = atlas({"hive_table": [table(1)], "hive_column": cols})
    call, _ = tools_over(fake)
    assert len(call("describe_catalog_tables", tables=["hive.s.t1"])["tables"][0]["columns"]) == 3
    monkeypatch.setattr(tools_module, "MAX_ITEMS", 2)
    out = call("describe_catalog_tables", tables=["hive.s.t1"])
    assert out["kind"] == "invalid_argument" and "fewer tables" in out["error"]


def test_a_long_list_of_names_is_asked_in_several_queries():
    """The URL of a query stays short."""
    names = [f"{'n' * 150}{i}" for i in range(20)]
    fake = atlas({})
    call, _ = tools_over(fake)
    out = call("describe_catalog_tables", tables=names, catalog="hive", schema="s")
    assert len(out["not_found"]) == 20
    assert len(queries_of(fake)) > 1 and max(map(len, queries_of(fake))) < 2500


@pytest.mark.parametrize(
    "args",
    [
        {"tables": []},
        {"tables": "hive.s.t1"},
        {"tables": ["hive.s.t"] * 101},
        {"tables": ["t1"], "catalog": "hive"},
        {"tables": ["other.s.t1"]},
        {"tables": ['hive.s.t" or name = "x']},
        {"tables": ["hive.s.*"]},
    ],
)
def test_names_atlas_is_never_asked(args):
    """No table, too many, half a name, a name that would leave its quotes."""
    fake = atlas({})
    call, _ = tools_over(fake)
    assert call("describe_catalog_tables", **args)["kind"] == "invalid_argument"
    assert fake.requests == []


# get_entities


def test_several_entities_come_in_one_request():
    """In the order asked, each once."""
    fake = atlas({}, {guid(n): {"name": f"t{n}"} for n in (1, 2)})
    call, _ = tools_over(fake)
    out = call("get_entities", guids=[guid(2), guid(1), guid(2)])
    assert [e["name"] for e in out["entities"]] == ["t2", "t1"]
    assert set(out) == {"entities"} and len(fake.requests) == 1


@pytest.mark.parametrize("refusal", [None, error(403, "ATLAS-403-00-001")])
def test_an_entity_missing_or_hidden_does_not_hide_the_others(refusal):
    """Atlas refuses the whole list: it is halved until the one is found."""
    fake = atlas({}, missing=[guid(3)], refusal=refusal)
    call, _ = tools_over(fake)
    out = call("get_entities", guids=[guid(n) for n in range(8)])
    assert len(out["entities"]) == 7 and out["not_read"] == [guid(3)]
    assert "entities_left" not in out and len(fake.requests) == 7


def test_the_requests_of_one_call_are_bounded():
    """Many missing: what was not settled is left for another call, never called missing."""
    fake = atlas({}, missing=[guid(n) for n in range(50)])
    call, _ = tools_over(fake)
    out = call("get_entities", guids=[guid(n) for n in range(50)])
    assert len(fake.requests) == tools_module._ENTITIES_REQUESTS
    assert out["entities"] == [] and len(out["entities_left"]) + len(out.get("not_read", [])) == 50


def test_the_entities_that_do_not_fit_are_left():
    """Named, to be asked again."""
    wide = {guid(n): {"name": f"t{n}", "description": "d" * 190} for n in range(20)}
    call, _ = tools_over(atlas({}, wide), max_result_bytes=4096)
    out = call("get_entities", guids=list(wide))
    assert [e["guid"] for e in out["entities"]] + out["entities_left"] == list(wide)


def test_entities_that_are_all_missing_are_an_error():
    """As get_entity answers for one."""
    call, _ = tools_over(atlas({}, missing=[guid(1)]))
    assert call("get_entities", guids=[guid(1)])["kind"] == "not_found"


def test_an_account_refused_is_not_sent_again():
    """A refusal of the account, not of an entity: one request, so that it is not locked."""
    fake = atlas({}, missing=[guid(1)], refusal=httpx.Response(401))
    call, _ = tools_over(fake)
    assert "error" in call("get_entities", guids=[guid(1), guid(2)])
    assert len(fake.requests) == 1


@pytest.mark.parametrize("guids", [[], guid(1), [guid(n) for n in range(51)], ["not a guid"]])
def test_guids_atlas_is_never_asked(guids):
    """None, a text, too many, one that is no GUID."""
    fake = atlas({})
    call, _ = tools_over(fake)
    assert call("get_entities", guids=guids)["kind"] == "invalid_argument"
    assert fake.requests == []


# The guidance


def test_the_guidance_speaks_of_the_tools_exposed_only():
    """Every grouped tool by default; none of a server that exposes none of them."""
    whole = guidance_for(core_config())
    for tool in ("list_catalog_tables", "describe_catalog_tables", "get_entities"):
        assert tool in whole
    one = guidance_for(core_config(toolsets="search"))
    assert "search_entities" in one and "list_catalog_tables" not in one
    assert guidance_for(core_config(toolsets="types")) == ""
