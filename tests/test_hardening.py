"""What the second audit found, kept fixed: an answer fits its byte bound whatever Atlas
holds, a page cut to fit is continued where it was cut, a select's rows are counted and
cleaned, and a failure is always an answer of a known kind, never a crash."""

import json

import httpx
import pytest

from akko_mcp_atlas.atlas.errors import AtlasUnavailable
from akko_mcp_atlas.shaping import Shaper
from akko_mcp_atlas.text import NAME_CHARS, QUALIFIED_NAME_CHARS, clean_name
from akko_mcp_atlas.tooling import bounded, size
from tests.atlas_double import TABLE_GUID, FakeAtlas, header, table_entity
from tests.test_tools import run
from tests.tool_doubles import atlas_tools

HIDDEN = "\u202e\U000e0041\u200b"  # a bidirectional override, a Unicode tag, a zero width


# MCP_MAX_RESULT_BYTES holds for every answer.


def _wide_entity(attributes: int, text: int) -> dict:
    doc = table_entity()
    doc["entity"]["attributes"].update({f"attr{i:04}": "v" * text for i in range(attributes)})
    doc["entity"]["customAttributes"] = {f"c{i}": "w" * text for i in range(50)}
    return doc


def test_an_entity_of_many_attributes_fits_the_byte_bound():
    """600 attributes of 2000 characters: the answer keeps MAX_FIELDS of them, counts the
    others, and is cut down until it fits; the naming fields stay whole."""
    doc = _wide_entity(600, 2000)
    fake = FakeAtlas({f"/v2/entity/guid/{TABLE_GUID}": doc})
    mcp, audit, _, _ = atlas_tools(fake, max_result_bytes=8192, text_chars=2000)
    raw = mcp.tools["get_entity"](guid=TABLE_GUID)
    out = json.loads(raw)
    assert len(raw.encode()) <= 8192
    assert out["guid"] == TABLE_GUID and out["qualified_name"] == "sales.orders@cm"
    assert out["truncated"] is True and out["truncated_reason"] == "bytes"
    assert out["attributes_cut"] >= 600 - 200
    assert audit.events[-1].truncated_reason == "bytes"


def test_an_answer_that_cannot_fit_is_a_too_large_error():
    """Whatever is dropped, the naming fields stay: when they alone pass the bound, the
    answer is a too_large error, noted in the audit."""
    answer = {"guid": "g" * 64, "qualified_name": "q" * 1000, "attributes": {"a": "x" * 500}}
    out = bounded(answer, 300, ())
    assert out["kind"] == "too_large" and "MCP_MAX_RESULT_BYTES" in out["error"]


def test_texts_are_cut_at_any_depth_before_anything_is_dropped():
    """A long text inside a mapping or a list is cut to 200 characters; a GUID or a
    qualified name never is."""
    answer = {
        "guid": "g",
        "qualified_name": "q" * 300,
        "attributes": {"note": "n" * 3000, "list": ["l" * 3000, 7]},
        "entities": [{"qualified_name": "e" * 300, "description": "d" * 3000}],
    }
    out = bounded(answer, 1500, ())
    assert out["qualified_name"] == "q" * 300
    assert out["attributes"] == {"note": "n" * 200, "list": ["l" * 200, 7]}
    assert out["entities"] == [{"qualified_name": "e" * 300, "description": "d" * 200}]
    assert size(out) <= 1500


def test_the_largest_entries_are_dropped_first_and_counted():
    """Past the cut texts, the largest entries of the mappings go first, then the largest
    fields; each is counted in <field>_cut, and a list counts its items."""
    answer = {
        "guid": "g",
        "attributes": {"big": ["b" * 150] * 6, "small": 1, "big_cut": 2},
        "labels": ["l" * 150] * 4,
        "custom": "c" * 150,
    }
    out = bounded(answer, 520, ())
    assert "big" not in out["attributes"] and out["attributes"]["small"] == 1
    assert "big_cut" not in out["attributes"] and out["attributes_cut"] == 1
    assert out["labels_cut"] == 4 and "labels" not in out
    assert size(out) <= 520


def test_a_mapping_is_dropped_whole_when_its_entries_are_not_enough():
    """A mapping whose entries all went, and the answer still too large: the mapping itself
    goes, its count kept."""
    answer = {"guid": "g", "attributes": {"a": "x" * 150, "b": "y" * 150}}
    out = bounded(answer, 90, ())
    assert out.get("kind") != "too_large"
    assert "attributes" not in out and out["attributes_cut"] == 2
    assert size(out) <= 90


def test_mappings_keep_max_fields_entries():
    """Attributes, relations, custom attributes, business metadata and its groups keep
    MAX_FIELDS entries each; the others are counted, or the group named in cut."""
    shaper = Shaper(100, 5, max_fields=2)
    entity = {
        "guid": "g",
        "attributes": {"qualifiedName": "q", "a": 1, "b": 2, "c": 3},
        "customAttributes": {"x": "1", "y": "2", "z": "3"},
        "businessAttributes": {"grp": {"k1": 1, "k2": 2, "k3": 3}},
    }
    out = shaper.entity(entity)
    assert out["attributes"] == {"a": 1, "b": 2} and out["attributes_cut"] == 1
    assert out["custom_attributes"] == {"x": "1", "y": "2"} and out["custom_attributes_cut"] == 1
    assert out["business_metadata"] == {"grp": {"k1": 1, "k2": 2}}
    assert "business.grp.*" in out["cut"]


# Pages continue where they were cut.


def test_a_glossary_page_cut_to_fit_goes_on_where_it_was_cut():
    """next_offset is the offset plus the glossaries kept, never the limit."""
    glossaries = [
        {"guid": f"g{i}", "name": f"G{i}", "shortDescription": "d" * 400} for i in range(10)
    ]
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/glossary": glossaries}), max_result_bytes=2048)
    out = run(mcp, "list_glossaries", limit=10, offset=20)
    kept = len(out["glossaries"])
    assert 0 < kept < 10 and out["glossaries_cut"] == 10 - kept
    assert out["count"] == kept and out["next_offset"] == 20 + kept


def test_a_short_page_has_no_next_offset():
    """Fewer items than the limit and nothing cut: the listing is over."""
    fake = FakeAtlas({"/v2/search/basic": {"entities": [header("g1", "hive_table", "a.b@c", "b")]}})
    mcp, _, _, _ = atlas_tools(fake)
    out = run(mcp, "search_entities", query="x", limit=5, offset=10)
    assert out["count"] == 1 and "next_offset" not in out


# A DSL select: its rows are what is counted, paged and cleaned.


def _select(rows):
    return {"/v2/search/dsl": {"attributes": {"name": ["name", "description"], "values": rows}}}


def test_a_select_counts_and_pages_its_rows():
    """A full page of rows: count and next_offset follow the rows, and so does the audit."""
    rows = [[f"t{i}", "d"] for i in range(3)]
    mcp, audit, _, _ = atlas_tools(FakeAtlas(_select(rows)))
    out = run(mcp, "search_dsl", query="hive_table select name, description", limit=3, offset=6)
    assert out["count"] == 3 and out["next_offset"] == 9
    assert audit.events[-1].rows == 3 and audit.events[-1].truncated


def test_a_select_cleans_its_names_and_cells():
    """Hidden characters are removed from column names and cells; a long cell is cut and
    named in cut by its column; a mapping cell is left out as null."""
    rows = [["a" + HIDDEN, "x" * 50], [{"nested": 1}, 5]]
    doc = {"attributes": {"name": ["na" + HIDDEN + "me", "description"], "values": rows}}
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/search/dsl": doc}), text_chars=10)
    out = run(mcp, "search_dsl", query="hive_table select name, description", limit=5)
    assert out["columns"] == ["name", "description"]
    assert out["rows"] == [["a", "x" * 10], [None, 5]]
    assert out["cut"] == ["rows.description"]
    assert out["count"] == 2 and "next_offset" not in out


def test_a_select_row_longer_than_its_columns_names_the_cell_by_position():
    """A cell past the named columns is named in cut by its position."""
    doc = {"attributes": {"name": ["n"], "values": [["a", "y" * 50]]}}
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/search/dsl": doc}), text_chars=10)
    out = run(mcp, "search_dsl", query="hive_table select name", limit=5)
    assert out["rows"] == [["a", "y" * 10]] and out["cut"] == ["rows.1"]


# Names and identifiers Atlas answers.


def test_a_long_qualified_name_is_served_whole():
    """A path past NAME_CHARS but within QUALIFIED_NAME_CHARS keeps its qualified name, so
    that an agent can read the entity by it; past that, it is dropped, never cut."""
    path = "s3a://bucket/" + "p/" * 200 + "file.parquet@primary"
    assert NAME_CHARS < len(path) <= QUALIFIED_NAME_CHARS
    fake = FakeAtlas({"/v2/search/basic": {"entities": [header("g1", "aws_s3_object", path, "f")]}})
    mcp, _, _, _ = atlas_tools(fake)
    assert run(mcp, "search_entities", query="x")["entities"][0]["qualified_name"] == path
    assert clean_name("q" * (QUALIFIED_NAME_CHARS + 1), QUALIFIED_NAME_CHARS) == ""


def test_lineage_edges_of_another_shape_are_left_out():
    """An edge whose ends are no texts (a list, a number) is ignored, never a crash; the
    ends kept are cleaned."""
    doc = {
        "baseEntityGuid": "a",
        "guidEntityMap": {"a": header("a", "t", "a@c", "a"), "b": header("b", "t", "b@c", "b")},
        "relations": [
            {"fromEntityId": ["a"], "toEntityId": "b"},
            {"fromEntityId": 1, "toEntityId": "b"},
            {"fromEntityId": "a", "toEntityId": "b"},
        ],
    }
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/lineage/a": doc}))
    assert run(mcp, "get_lineage", guid="a")["edges"] == [{"from": "a", "to": "b"}]


def test_a_type_attribute_keeps_its_flags_and_cleans_its_names():
    """The fields of a type's attribute: names cleaned, flags kept as booleans."""
    doc = {
        "name": "t",
        "category": "ENTITY",
        "attributeDefs": [{"name": "a" + HIDDEN, "typeName": "string", "isOptional": True}],
        "relationshipAttributeDefs": "not a list",
    }
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/types/typedef/name/t": doc}))
    out = run(mcp, "get_type", name="t")
    assert out["attributes"] == [{"name": "a", "typeName": "string", "isOptional": True}]
    assert "relationship_attributes" not in out


def test_related_terms_of_another_shape_are_ignored():
    """A related-terms field that is no list is ignored, never iterated."""
    doc = {
        "guid": "t1",
        "name": "T",
        "synonyms": "x",
        "seeAlso": [{"termGuid": "t2", "displayText": "U"}],
    }
    mcp, _, _, _ = atlas_tools(FakeAtlas({"/v2/glossary/term/t1": doc}))
    out = run(mcp, "get_term", guid="t1")
    assert out["related_terms"] == {"seeAlso": [{"guid": "t2", "name": "U"}]}


# A failure is an answer.


class _Failing:
    """An identity whose credentials fail with ``exc``."""

    mode = "service"

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    async def credentials(self):
        raise self.exc


@pytest.mark.parametrize(
    "exc, kind",
    [
        (RuntimeError("https://idp.internal/token said no"), "other"),
        (KeyError("x"), "other"),
        (AtlasUnavailable("the identity provider could not be reached"), "unavailable"),
    ],
)
def test_an_unforeseen_failure_is_an_answer_of_a_known_kind(exc, kind):
    """Whatever a call fails on, the agent gets {"error", "kind"} and the audit a code; an
    unforeseen failure says its type only."""
    mcp, audit, _, tools = atlas_tools()
    tools.identity = _Failing(exc)
    out = run(mcp, "get_entity", guid=TABLE_GUID)
    assert out["kind"] == kind
    assert "idp.internal" not in out["error"]
    assert not audit.events[-1].ok


def test_json_nested_past_what_python_reads_is_unavailable():
    """Atlas answering JSON nested deeper than the parser goes: unavailable, never a
    RecursionError."""
    deep = ("[" * 100_000 + "]" * 100_000).encode()
    fake = FakeAtlas(
        {
            f"/v2/entity/guid/{TABLE_GUID}": httpx.Response(
                200, content=deep, headers={"content-type": "application/json"}
            )
        }
    )
    mcp, _, _, _ = atlas_tools(fake, max_result_bytes=4096)
    assert run(mcp, "get_entity", guid=TABLE_GUID)["kind"] == "unavailable"


@pytest.mark.parametrize(
    "code",
    ["ATLAS-404-00-005" + "x" * 2000, "ATLAS-anything", ["ATLAS-404-00-005"]],
)
def test_an_error_code_atlas_does_not_make_is_not_one(code):
    """A 404 whose errorCode is no Atlas code (any length, any text) is not an Atlas
    not-found: Atlas-controlled text reaches neither the audit nor the agent."""
    body = json.dumps({"errorCode": code, "errorMessage": "no"})
    fake = FakeAtlas(
        {
            f"/v2/entity/guid/{TABLE_GUID}": httpx.Response(
                404, content=body.encode(), headers={"content-type": "application/json"}
            )
        }
    )
    mcp, audit, _, _ = atlas_tools(fake)
    out = run(mcp, "get_entity", guid=TABLE_GUID)
    assert out["kind"] == "unavailable" and "x" * 50 not in out["error"]
    assert "x" * 50 not in (audit.events[-1].error or "")


def test_a_nested_error_body_has_no_code():
    """An error body nested past what the parser reads has no Atlas code."""
    deep = ("[" * 100_000 + "]" * 100_000).encode()
    fake = FakeAtlas(
        {
            f"/v2/entity/guid/{TABLE_GUID}": httpx.Response(
                404, content=deep, headers={"content-type": "application/json"}
            )
        }
    )
    mcp, _, _, _ = atlas_tools(fake)
    assert run(mcp, "get_entity", guid=TABLE_GUID)["kind"] == "unavailable"
