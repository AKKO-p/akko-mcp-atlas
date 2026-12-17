"""Atlas answers a field of an unexpected shape: the tool ignores it, never fails on it, and
fills in what Atlas left out from what it sent in the same answer."""

import json

from tests.atlas_double import (
    COLUMN_GUID,
    GLOSSARY_GUID,
    TABLE_GUID,
    TERM_GUID,
    FakeAtlas,
    default_routes,
    table_entity,
)
from tests.tool_doubles import atlas_tools


def _run(mcp, tool, **args):
    return json.loads(mcp.tools[tool](**args))


def test_a_list_field_of_another_shape_is_ignored_not_iterated():
    """A number, a text or an object where Atlas answers a list: no TypeError reaches the
    agent, the field is taken as empty."""
    routes = default_routes()
    lineage = dict(routes[f"/v2/lineage/{TABLE_GUID}"], relations=5)
    glossary = dict(routes[f"/v2/glossary/{GLOSSARY_GUID}"], terms=3, categories="x")
    term = dict(
        routes[f"/v2/glossary/term/{TERM_GUID}"],
        examples="ACME",
        categories={"a": 1},
        assignedEntities=7,
    )
    typedef = dict(routes["/v2/types/typedef/name/hive_table"], attributeDefs="x", elementDefs=1)
    fake = FakeAtlas(
        {
            f"/v2/lineage/{TABLE_GUID}": lineage,
            f"/v2/glossary/{GLOSSARY_GUID}": glossary,
            f"/v2/glossary/{GLOSSARY_GUID}/terms/headers": {"odd": 3},
            f"/v2/glossary/{GLOSSARY_GUID}/categories/headers": "x",
            f"/v2/glossary/term/{TERM_GUID}": term,
            "/v2/types/typedef/name/hive_table": typedef,
        }
    )
    mcp, *_ = atlas_tools(fake)
    assert _run(mcp, "get_lineage", guid=TABLE_GUID)["edges"] == []
    out = _run(mcp, "get_glossary", guid=GLOSSARY_GUID)
    assert "terms" not in out and "categories" not in out and "error" not in out
    out = _run(mcp, "get_term", guid=TERM_GUID)
    assert "examples" not in out and "assigned_entities" not in out and "error" not in out
    out = _run(mcp, "get_type", name="hive_table")
    assert "attributes" not in out and "values" not in out and "error" not in out


def test_a_related_entity_without_a_name_is_named_from_the_referred_entities():
    """Atlas 2.3 sends no displayText for some relations: the name comes from the entity it
    referred to in the same answer, when it did."""
    entity = table_entity()
    for ref in entity["entity"]["relationshipAttributes"]["columns"]:
        ref.pop("displayText")
    entity["entity"]["relationshipAttributes"]["db"].pop("displayText")
    fake = FakeAtlas({f"/v2/entity/guid/{TABLE_GUID}": entity})
    mcp, *_ = atlas_tools(fake)
    relations = _run(mcp, "get_entity", guid=TABLE_GUID)["relations"]
    assert [c["name"] for c in relations["columns"]] == ["customer_id", "amount"]
    assert relations["columns"][0]["guid"] == COLUMN_GUID
    assert "name" not in relations["db"]  # the database was not referred to: no name invented


def test_an_entity_without_referred_entities_keeps_its_references_as_they_are():
    entity = table_entity()
    entity.pop("referredEntities")
    entity["entity"]["relationshipAttributes"]["columns"][0].pop("displayText")
    fake = FakeAtlas({f"/v2/entity/guid/{TABLE_GUID}": entity})
    mcp, *_ = atlas_tools(fake)
    columns = _run(mcp, "get_entity", guid=TABLE_GUID)["relations"]["columns"]
    assert "name" not in columns[0] and columns[1]["name"] == "amount"
