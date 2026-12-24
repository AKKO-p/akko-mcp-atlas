"""The filters of search_entities Atlas applies (owner, date of change) or that the server
checks itself (label, what is missing), the overview of the catalogue, and the parameters of a
table an entity's answer keeps."""

import json

import httpx
import pytest

from akko_mcp_atlas import tools as tools_module
from akko_mcp_atlas.shaping import Shaper
from tests.atlas_double import FakeAtlas, header
from tests.test_grouped_reads import atlas, guid, queries_of, tools_over

TABLES = 'Asset where (__typeName = "hive_table" or __typeName = "iceberg_table") and '


def table(n, owner="etl", labels=(), **attributes):
    """The header of a table."""
    more = {"owner": owner, **attributes} if owner is not None else attributes
    found = header(guid(n), "hive_table", f"s.t{n}@cm", f"t{n}", **more)
    return {**found, "labels": list(labels)}


# The filters, as DSL.


@pytest.mark.parametrize(
    ("args", "dsl"),
    [
        ({"owner": "Alice"}, 'Asset where owner = "Alice" and __state = "ACTIVE" orderby name'),
        (
            {"owner": "etl", "type_name": "hive_table", "classification": "PII", "query": "Ord"},
            'hive_table isa PII where owner = "etl" and (name like "*Ord*" or name like "*ord*") '
            'and __state = "ACTIVE" orderby name',
        ),
        (
            {"modified_after": "2026-01-31"},
            'Asset where __modificationTimestamp >= "2026-01-31T00:00:00.000Z" and '
            '__state = "ACTIVE" orderby __modificationTimestamp desc',
        ),
        (
            {"modified_after": "2026-01-31T08:00:00+02:00", "include_deleted": True},
            'Asset where __modificationTimestamp >= "2026-01-31T06:00:00.000Z" '
            "orderby __modificationTimestamp desc",
        ),
        (
            {"label": "gold", "database": "S"},
            TABLES + 'qualifiedName like "s.*" and __labels like "*|gold|*" and '
            '__state = "ACTIVE" orderby name',
        ),
        ({"missing": "owner"}, TABLES + '__state = "ACTIVE" orderby name'),
        (
            {"missing": "owner", "type_name": "hive_db", "include_deleted": True},
            'hive_db where __typeName like "*" orderby name',
        ),
    ],
)
def test_the_filters_make_one_dsl_query(args, dsl):
    """Exact values; tables only when something is missing and no type is given."""
    fake = atlas({})
    call, _ = tools_over(fake)
    assert "error" not in call("search_entities", **args)
    assert queries_of(fake) == [dsl]


@pytest.mark.parametrize(
    "args",
    [
        {"owner": 'a" or owner like "*'},
        {"owner": "a\\"},
        {"owner": "a\x00"},
        {"label": 'gold"'},
        {"label": "x" * 51},
        {"label": 3},
        {"modified_after": "yesterday"},
        {"modified_after": 20260131},
        {"modified_after": "0001-01-01T00:00:00+05:00"},
        {"missing": "comment"},
        {"owner": "etl", "term": "a@b"},
        {"owner": "etl", "query": 'x"'},
        {"missing": "none"},
    ],
)
def test_a_filter_atlas_is_never_asked(args):
    """Nothing that closes a quote, no date Atlas would misread, no filter with a term."""
    fake = atlas({})
    call, _ = tools_over(fake)
    assert call("search_entities", **args)["kind"] == "invalid_argument"
    assert fake.requests == []


# What the server checks itself.


def test_a_label_atlas_answers_loosely_is_checked():
    """Atlas finds gold for gol: only the exact label is answered."""
    found = [table(1, labels=["gold"]), table(2, labels=["golden"]), table(3)]
    call, _ = tools_over(atlas({"Asset": found}, {guid(1): {"comment": "Orders"}}))
    out = call("search_entities", label="gold")
    assert [(e["name"], e["description"]) for e in out["entities"]] == [("t1", "Orders")]
    assert out["count"] == 1 and "next_offset" not in out
    assert call("search_entities", label="gol")["hint"].startswith("nothing matched")


def test_what_has_no_owner():
    """Absent, empty or blank; an entity hidden from the caller is left out."""
    hidden = {**table(5, owner=None), "guid": "-1"}
    found = [table(1), table(2, owner=None), table(3, owner=""), table(4, owner=" "), hidden]
    call, audit = tools_over(atlas({"Asset": found}))
    out = call("search_entities", missing="owner")
    assert [e["name"] for e in out["entities"]] == ["t2", "t3", "t4"]
    assert audit.events[-1].rows == 3


def test_what_has_no_description_nor_comment():
    """A table with a comment only is described; one whose comment was not read is counted,
    never said to have none."""
    found = [table(1, description="d"), table(2), table(3), table(4)]
    texts = {
        guid(2): {"comment": "c"},
        guid(3): {"comment": " "},
        guid(4): {"userDescription": "u"},
    }
    call, _ = tools_over(atlas({"Asset": found}, texts))
    out = call("search_entities", missing="description")
    assert [e["name"] for e in out["entities"]] == ["t3"] and "not_checked" not in out
    call, _ = tools_over(atlas({"Asset": found}, missing=[guid(3)]))
    out = call("search_entities", missing="description")
    assert out["entities"] == [] and out["not_checked"] == 3 and "no proof" in out["hint"]


def test_the_pages_of_a_scan_neither_skip_nor_repeat():
    """next_offset counts the entities read, not those answered."""
    found = [table(n, owner="etl" if n % 3 else None) for n in range(250)]
    fake = atlas({"Asset": found})
    call, _ = tools_over(fake)
    names, offset, calls = [], 0, 0
    while offset is not None:
        out = call("search_entities", missing="owner", limit=20, offset=offset)
        names += [e["name"] for e in out["entities"]]
        offset, calls = out.get("next_offset"), calls + 1
    assert names == [f"t{n}" for n in range(0, 250, 3)] and calls == 5


def test_a_scan_is_bounded_and_says_where_to_go_on():
    """Nothing found in what one call reads: not the end."""
    fake = atlas({"Asset": [table(n) for n in range(tools_module._SCANNED + 1)]})
    call, _ = tools_over(fake)
    out = call("search_entities", missing="owner")
    assert out["entities"] == [] and out["next_offset"] == tools_module._SCANNED
    assert "next_offset" in out["hint"] and len(fake.requests) == 5


def test_a_scan_cut_to_fit_goes_on_where_it_was_cut():
    """The byte bound drops entities: the next page starts at the first of them."""
    found = [table(n, owner=None, description="d" * 200) for n in range(40)]
    call, _ = tools_over(atlas({"Asset": found}), max_result_bytes=4096)
    out = call("search_entities", missing="owner", limit=40)
    assert 0 < out["count"] < 40 and out["next_offset"] == out["count"]


def test_a_scan_that_cannot_fit_is_an_error(monkeypatch):
    """As bounded answers it."""
    monkeypatch.setattr(tools_module, "bounded", lambda *a: {"error": "too large"})
    call, _ = tools_over(atlas({"Asset": [table(1, owner=None)]}))
    assert call("search_entities", missing="owner") == {"error": "too large"}


# get_catalog_overview


def metrics(**data):
    """What /admin/metrics answers."""
    return FakeAtlas({"/admin/metrics": lambda request: {"data": data}})


def test_the_overview_counts_the_catalogue_in_one_request():
    """The largest types first; the types of tables always told; kept for the next call."""
    fake = metrics(
        general={"collectionTime": 1700000000000},
        entity={
            "entityActive": {"hive_db": 2, "hive_table": 7, "kafka_topic": 0, "x": True, "y": "3"},
            "entityDeleted": {"hive_table": 4},
        },
        tag={"tagEntities": {"PII": 5, "GDPR": 9}},
    )
    call, _ = tools_over(fake)
    out = call("get_catalog_overview")
    assert out == {
        "as_of": "2023-11-14T22:13:20.000Z",
        "entities": 9,
        "entities_deleted": 4,
        "tables": {"hive_table": 7, "iceberg_table": 0},
        "types": {"hive_table": 7, "hive_db": 2},
        "classifications": {"GDPR": 9, "PII": 5},
    }
    assert list(out["types"]) == ["hive_table", "hive_db"]
    assert call("get_catalog_overview") == out and len(fake.requests) == 1


@pytest.mark.parametrize("answer", [{}, {"data": {"entity": {}}}, []])
def test_an_overview_without_counts_is_an_error_never_a_zero(answer):
    """An Atlas that answers another document."""
    fake = FakeAtlas({"/admin/metrics": lambda request: httpx.Response(200, json=answer)})
    call, _ = tools_over(fake)
    assert call("get_catalog_overview")["kind"] == "not_found"


# parameters


def test_an_entity_tells_the_known_parameters_of_a_table_and_counts_the_others():
    """A parameter anyone may write, a credential included, is counted only."""
    shaper = Shaper(100, 10)
    given = {"table_type": "ICEBERG", "numRows": "3", "s3.secret-key": "k", "totalSize": ""}
    out = shaper.entity({"guid": "g", "attributes": {"parameters": given}})
    assert out["parameters"] == {"table_type": "ICEBERG", "numRows": "3"}
    assert out["parameters_cut"] == 2 and '"k"' not in json.dumps(out)
    assert "parameters" not in shaper.entity({"guid": "g", "attributes": {"parameters": "x"}})
