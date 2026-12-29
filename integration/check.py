"""The live checks, inside the compose network: Keycloak, Apache Atlas and the servers.

Each check prints OK or FAIL; the exit code is 1 when one fails. Run by run.sh.

    python check.py

The run seeds Atlas first (a database and a table of the cluster `primary`, as the admin
account, straight to Atlas's REST API), then drives each server over streamable HTTP as an MCP
host would: initialize, tools/list, tools/call.
"""

import base64
import json
import os
import sys
import time

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

KEYCLOAK = "https://keycloak:8443/realms/integration/protocol/openid-connect/token"
CA = "/certs/ca.crt"
PASSWORD = os.environ["INTEGRATION_PASSWORD"]
CLIENT_SECRET = os.environ["MCP_CLIENT_SECRET"]
# Atlas itself, for the seed only: the image's test account, over the compose network.
ATLAS = "http://atlas:21000/api/atlas"
ATLAS_ADMIN = ("admin", "admin")
# Both servers live in the Atlas container's network namespace (compose.yaml).
SERVICE = "http://atlas:3000/mcp"
JWT = "http://atlas:3100/mcp"
DEFAULT_TOOLS = {
    "search_entities",
    "search_dsl",
    "get_catalog_overview",
    "get_entity",
    "get_entities",
    "get_entity_by_name",
    "list_catalog_tables",
    "describe_catalog_table",
    "describe_catalog_tables",
    "get_entity_classifications",
    "get_entity_audit",
    "get_lineage",
    "list_glossaries",
    "get_glossary",
    "get_term",
    "list_types",
    "get_type",
    "get_server_info",
}
DB_QN, TABLE_QN = "it_sales@primary", "it_sales.orders@primary"
NO_GUID = "00000000-0000-4000-8000-000000000000"
ICE_QN, ICE_TEXT = "it_sales.events@primary", "Events of the integration run"
GLOSSARY = "Integration"
TERM = "Chiffre d'affaires"  # an apostrophe, which Atlas drops from what it compares
TABLE_TEXT = "Purchase orders of the integration run"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append((name, ok, "" if ok else str(detail)[:400]))


def token(user: str, client: str) -> str:
    r = httpx.post(
        KEYCLOAK,
        data={
            "grant_type": "password",
            "client_id": client,
            "username": user,
            "password": PASSWORD,
        },
        verify=CA,
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def claims(jwt: str) -> dict:
    """The payload of a JWT, unverified: what the check reads of a token it was just given."""
    payload = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def audiences(jwt: str) -> set[str]:
    aud = claims(jwt).get("aud", [])
    return {aud} if isinstance(aud, str) else set(aud)


def seed_iceberg(entities: list) -> None:
    """Add to ``entities`` an Iceberg table of two columns, of types that extend Hive's as some
    distributions of Atlas define them: ``columns`` comes from two relationships."""
    ends = {"cardinality": "SET", "isContainer": True, "isLegacyAttribute": True}
    model = {
        "entityDefs": [
            {"name": f"iceberg_{kind}", "superTypes": [f"hive_{kind}"], "typeVersion": "1.0"}
            for kind in ("table", "column")
        ],
        "relationshipDefs": [
            {
                "name": "iceberg_table_columns",
                "typeVersion": "1.0",
                "relationshipCategory": "COMPOSITION",
                "relationshipLabel": "__iceberg_table.columns",
                "propagateTags": "NONE",
                "endDef1": {"type": "iceberg_table", "name": "columns", **ends},
                "endDef2": {
                    "type": "iceberg_column",
                    "name": "table",
                    "cardinality": "SINGLE",
                    "isContainer": False,
                    "isLegacyAttribute": True,
                },
            },
            {
                "name": "iceberg_table_db",
                "serviceType": "hive",
                "typeVersion": "1.0",
                "relationshipCategory": "AGGREGATION",
                "relationshipLabel": "__iceberg_table.db",
                "propagateTags": "NONE",
                "endDef1": {
                    "type": "iceberg_table",
                    "name": "db",
                    "cardinality": "SINGLE",
                    "isContainer": False,
                    "isLegacyAttribute": True,
                },
                "endDef2": {
                    "type": "hive_db",
                    "name": "tables",
                    "cardinality": "SET",
                    "isContainer": True,
                },
            },
        ],
    }
    r = httpx.post(f"{ATLAS}/v2/types/typedefs", json=model, auth=ATLAS_ADMIN, timeout=60)
    check("seed: Atlas creates the Iceberg types", r.status_code == 200, r.text)
    table = {"typeName": "iceberg_table", "guid": "-10"}
    database = {"typeName": "hive_db", "guid": "-1", "relationshipType": "iceberg_table_db"}
    entities.append(
        {
            **table,
            "attributes": {"qualifiedName": ICE_QN, "name": "events", "comment": ICE_TEXT},
            "relationshipAttributes": {"db": database},
        }
    )
    for position, name in enumerate(("id", "at")):
        entities.append(
            {
                "typeName": "iceberg_column",
                "attributes": {
                    "qualifiedName": f"it_sales.events.{name}@primary",
                    "name": name,
                    "type": "string",
                    "position": position,
                },
                "relationshipAttributes": {
                    "table": {**table, "relationshipType": "iceberg_table_columns"}
                },
            }
        )


def seed_term() -> None:
    """A glossary term assigned to the table ``orders`` alone, unless a run before left it."""
    with httpx.Client(auth=ATLAS_ADMIN, timeout=60) as atlas:
        r = atlas.post(f"{ATLAS}/v2/glossary", json={"name": GLOSSARY})
        if r.status_code == 409:
            check("seed: the glossary term is there", True)
            return
        anchor = {"glossaryGuid": r.json().get("guid")}
        r = atlas.post(f"{ATLAS}/v2/glossary/term", json={"name": TERM, "anchor": anchor})
        path = f"/v2/entity/uniqueAttribute/type/hive_table?attr:qualifiedName={TABLE_QN}"
        table = atlas.get(ATLAS + path).json()["entity"]["guid"]
        r = atlas.post(
            f"{ATLAS}/v2/glossary/terms/{r.json().get('guid')}/assignedEntities",
            json=[{"guid": table}],
        )
        check("seed: a glossary term is assigned to the table", r.status_code == 204, r.text)


def seed() -> None:
    """A hive_db and a hive_table in Atlas, then wait until the search index serves the table."""
    entities = {
        "entities": [
            {
                "typeName": "hive_db",
                "guid": "-1",
                "attributes": {
                    "qualifiedName": DB_QN,
                    "name": "it_sales",
                    "clusterName": "primary",
                    "description": "Sales of the integration run",
                },
            },
            {
                "typeName": "hive_table",
                "attributes": {
                    "qualifiedName": TABLE_QN,
                    "name": "orders",
                    "owner": "integration",
                    "description": TABLE_TEXT,
                    "parameters": {"numRows": "3", "a_job": "x"},
                },
                "labels": ["gold"],
                "relationshipAttributes": {"db": {"typeName": "hive_db", "guid": "-1"}},
            },
        ]
    }
    # A database whose name starts as the first: its table is never one of the first.
    near = {"qualifiedName": "it_sales2@primary", "name": "it_sales2", "clusterName": "primary"}
    entities["entities"] += [
        {"typeName": "hive_db", "guid": "-2", "attributes": near},
        {
            "typeName": "hive_table",
            "attributes": {"qualifiedName": "it_sales2.refunds@primary", "name": "refunds"},
            "relationshipAttributes": {"db": {"typeName": "hive_db", "guid": "-2"}},
        },
    ]
    seed_iceberg(entities["entities"])
    r = httpx.post(f"{ATLAS}/v2/entity/bulk", json=entities, auth=ATLAS_ADMIN, timeout=60)
    check("seed: Atlas creates the database and the table", r.status_code == 200, r.text)
    for _ in range(60):
        found = httpx.get(
            f"{ATLAS}/v2/search/basic",
            params={"typeName": "hive_table", "query": "orders"},
            auth=ATLAS_ADMIN,
            timeout=30,
        ).json()
        if any(
            e.get("attributes", {}).get("qualifiedName") == TABLE_QN
            for e in found.get("entities", [])
        ):
            check("seed: the search index serves the table", True)
            seed_term()
            return
        time.sleep(2)
    check("seed: the search index serves the table", False, "not indexed within 120 s")


async def tool_calls(url: str, bearer: str, fn) -> object:
    """Open a session as the bearer's owner and hand `fn` the session and `call(tool, **args)`."""
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {bearer}"})
    async with streamable_http_client(url, http_client=http) as (read, write, *_):
        async with ClientSession(read, write) as s:
            init = await s.initialize()

            async def call(tool: str, **args: object) -> dict:
                res = await s.call_tool(tool, args)
                text = res.content[0].text if res.content else ""
                try:
                    return json.loads(text)
                except ValueError:
                    return {"error": text}

            return await fn(init, s, call)


def use(url: str, bearer: str, fn) -> object:
    return anyio.run(tool_calls, url, bearer, fn)


def door(url: str) -> None:
    """No token, and a token issued for Atlas, are both refused with 401 before any tool."""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "integration", "version": "0"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream"}
    r = httpx.post(url, json=body, headers=headers, timeout=20)
    check(f"{url}: no token is refused 401", r.status_code == 401, r.status_code)
    atlas_token = token("alice", "atlas-cli")
    r = httpx.post(
        url, json=body, headers={**headers, "Authorization": f"Bearer {atlas_token}"}, timeout=20
    )
    check(f"{url}: a token issued for Atlas is refused 401", r.status_code == 401, r.status_code)


async def service_session(init, s, call) -> dict:
    listed = (await s.list_tools()).tools
    found = await call("search_entities", type_name="hive_table", query="orders")
    entity = next((e for e in found.get("entities", []) if e.get("qualified_name") == TABLE_QN), {})
    return {
        "instructions": init.instructions or "",
        "server": init.server_info.name,
        "tools": {t.name: t.annotations for t in listed},
        "info": await call("get_server_info"),
        "types": await call("list_types", category="entity", name_contains="hive_t"),
        "classifications": await call("list_types", category="classification"),
        "found": found,
        "entity": entity,
        "by_guid": await call("get_entity", guid=entity["guid"]) if entity.get("guid") else {},
        "by_name": await call(
            "get_entity_by_name", type_name="hive_table", qualified_name=TABLE_QN
        ),
        "described": await call("describe_catalog_table", table="lake.it_sales.orders"),
        "iceberg": await call("describe_catalog_table", table="lake.it_sales.events"),
        "database": await call("search_entities", database="it_sales"),
        "owner": await call("search_entities", owner="integration"),
        "label": await call("search_entities", label="gold"),
        "loose_label": await call("search_entities", label="gol"),
        "term": await call("search_entities", term=f"{TERM}@{GLOSSARY}"),
        "term_name": await call("search_entities", term=TERM, type_name="hive_table"),
        "no_term": await call("search_entities", term=f"No such@{GLOSSARY}"),
        "recent": await call("search_entities", modified_after="2020-01-01", database="it_sales"),
        "future": await call("search_entities", modified_after="2100-01-01"),
        "no_owner": await call("search_entities", missing="owner", database="it_sales"),
        "no_text": await call("search_entities", missing="description", database="it_sales"),
        "overview": await call("get_catalog_overview"),
        "base": await call("get_entity_by_name", type_name="hive_db", qualified_name=DB_QN),
        "listed": await call("list_catalog_tables", catalog="lake", schema="it_sales"),
        "several": await call(
            "describe_catalog_tables",
            tables=["events", "orders", "absent"],
            catalog="lake",
            schema="it_sales",
        ),
        "entities": await call("get_entities", guids=[entity.get("guid", NO_GUID), NO_GUID]),
        "unmapped": await call("describe_catalog_table", table="other.it_sales.orders"),
        "dsl": await call("search_dsl", query='hive_table where name = "orders"'),
        "empty": await call("search_entities"),
        "type": await call("get_type", name="hive_table"),
        "missing": await call(
            "get_entity_by_name", type_name="hive_table", qualified_name="no.such@x"
        ),
    }


def check_service() -> None:
    door(SERVICE)
    got = use(SERVICE, token("alice", "mcp-host"), service_session)
    tools = got["tools"]
    check("service: the default tools are listed", set(tools) == DEFAULT_TOOLS, sorted(tools))
    check(
        "service: every tool is annotated read-only and not destructive",
        all(a and a.read_only_hint and not a.destructive_hint for a in tools.values()),
        tools,
    )
    check(
        "service: the host is told that every caller reads Atlas as one account",
        "ATLAS_IDENTITY_MODE=service" in got["instructions"] and "admin" in got["instructions"],
        got["instructions"],
    )
    info = got["info"]
    check(
        "get_server_info: Atlas 2.3, the mode and the mapped catalogs",
        str(info.get("atlas_version", "")).startswith("2.3")
        and info.get("identity_mode") == "service"
        and info.get("trino_catalogs") == ["lake"],
        info,
    )
    check(
        "list_types: hive_table among the entity types, filtered by name",
        "hive_table" in got["types"].get("types", [])
        and all("hive_t" in t.lower() for t in got["types"].get("types", [])),
        got["types"],
    )
    check(
        "list_types: the classifications answer a list",
        isinstance(got["classifications"].get("types"), list),
        got["classifications"],
    )
    entity = got["entity"]
    check(
        "search_entities: the seeded table, its type, description and Trino name",
        entity.get("type") == "hive_table"
        and entity.get("description") == TABLE_TEXT
        and "lake.it_sales.orders" in json.dumps(entity.get("trino_names", "")),
        got["found"],
    )
    check(
        "get_entity: the table by its GUID",
        got["by_guid"].get("qualified_name") == TABLE_QN or got["by_guid"].get("name") == "orders",
        got["by_guid"],
    )
    check(
        "get_entity_by_name: the table by type and qualified name",
        "error" not in got["by_name"] and "orders" in json.dumps(got["by_name"]),
        got["by_name"],
    )
    check(
        "describe_catalog_table: the Trino name resolves through ATLAS_CLUSTERS",
        "error" not in got["described"] and TABLE_TEXT in json.dumps(got["described"]),
        got["described"],
    )
    check(
        "describe_catalog_table: an Iceberg table with its columns, in their position",
        [c.get("name") for c in got["iceberg"].get("columns", [])] == ["id", "at"],
        got["iceberg"],
    )
    check(
        "search_entities: the tables of a database, with their comment, none of it_sales2",
        [(e.get("name"), e.get("description")) for e in got["database"].get("entities", [])]
        == [("events", ICE_TEXT), ("orders", TABLE_TEXT)],
        got["database"],
    )
    names = {
        key: sorted(e.get("name", "") for e in got[key].get("entities", ["error"]))
        if "error" not in got[key]
        else got[key]
        for key in (
            "owner",
            "label",
            "loose_label",
            "term",
            "term_name",
            "no_term",
            "recent",
            "future",
            "no_owner",
            "no_text",
        )
    }
    check(
        "search_entities: the owner, a label and a term (exactly), the date, what is missing",
        names
        == {
            "owner": ["orders"],
            "label": ["orders"],
            "loose_label": [],
            "term": ["orders"],
            "term_name": ["orders"],
            "no_term": [],
            "recent": ["events", "orders"],
            "future": [],
            "no_owner": ["events"],
            "no_text": [],
        },
        names,
    )
    check(
        "get_catalog_overview: how many tables of each type",
        got["overview"].get("tables") == {"hive_table": 2, "iceberg_table": 1},
        got["overview"],
    )
    check(
        "get_entity: the known parameters of a table, the others counted",
        got["by_guid"].get("parameters") == {"numRows": "3"}
        and got["by_guid"].get("parameters_cut") == 1,
        got["by_guid"],
    )
    check(
        "list_catalog_tables: the tables of a schema by their Trino names, none of it_sales2",
        [(t.get("name"), t.get("description")) for t in got["listed"].get("tables", [])]
        == [("lake.it_sales.events", ICE_TEXT), ("lake.it_sales.orders", TABLE_TEXT)],
        got["listed"],
    )
    check(
        "get_entity_by_name: a database says that its tables may be a part of them",
        "list_catalog_tables" in got["base"].get("hint", ""),
        got["base"],
    )
    check(
        "describe_catalog_tables: two tables with their columns, an absent one named",
        [
            (t.get("name"), "id" in [c.get("name") for c in t.get("columns", [])])
            for t in got["several"].get("tables", [])
        ]
        == [("lake.it_sales.events", True), ("lake.it_sales.orders", False)]
        and got["several"].get("not_found") == ["lake.it_sales.absent"],
        got["several"],
    )
    check(
        "get_entities: the entity Atlas holds, and the one it does not",
        [e.get("name") for e in got["entities"].get("entities", [])] == ["orders"]
        and got["entities"].get("not_read") == [NO_GUID],
        got["entities"],
    )
    check(
        "service: the host is told how to read the catalogue in few calls",
        "list_catalog_tables" in got["instructions"],
        got["instructions"],
    )
    check(
        "describe_catalog_table: a catalog mapped to no cluster is refused, naming those there are",
        got["unmapped"].get("kind") == "invalid_argument"
        and "it has: lake" in got["unmapped"].get("error", ""),
        got["unmapped"],
    )
    check(
        "search_dsl: the table by a DSL query",
        any(e.get("qualified_name") == TABLE_QN for e in got["dsl"].get("entities", [])),
        got["dsl"],
    )
    check(
        "search_entities: a search without criteria is refused as an invalid argument",
        got["empty"].get("kind") == "invalid_argument",
        got["empty"],
    )
    check(
        "get_type: hive_table is an entity type",
        got["type"].get("category") == "entity",
        got["type"],
    )
    check(
        "get_entity_by_name: an unknown entity answers not_found",
        got["missing"].get("kind") == "not_found",
        got["missing"],
    )


async def jwt_session(init, s, call) -> dict:
    return {
        "tools": {t.name for t in (await s.list_tools()).tools},
        "info": await call("get_server_info"),
    }


def check_jwt() -> None:
    door(JWT)
    # The exchange the server makes, made here: the caller's token for one whose audience is
    # atlas, that names the same user.
    alice = token("alice", "mcp-host")
    check("keycloak: alice's token is issued for the server", "akko-mcp-atlas" in audiences(alice))
    r = httpx.post(
        KEYCLOAK,
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token": alice,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "audience": "atlas",
        },
        auth=("akko-mcp-atlas", CLIENT_SECRET),
        verify=CA,
        timeout=20,
    )
    exchanged = r.json().get("access_token", "") if r.status_code == 200 else ""
    check(
        "keycloak: the server's client exchanges it for a token issued for atlas, for alice",
        bool(exchanged)
        and "atlas" in audiences(exchanged)
        and claims(exchanged).get("preferred_username") == "alice",
        r.text,
    )
    got = use(JWT, alice, jwt_session)
    check("jwt: the default tools are listed", got["tools"] == DEFAULT_TOOLS, sorted(got["tools"]))
    info = got["info"]
    # This Atlas has no Knox: it refuses the exchanged token, and the server says so. A refusal
    # by the identity provider would name it instead.
    check(
        "jwt: the exchanged token reaches Atlas, which refuses it; no account of the server's",
        info.get("kind") == "permission"
        and "atlas" in info.get("error", "").lower()
        and "identity provider" not in info.get("error", ""),
        info,
    )


def main() -> int:
    seed()
    for part in (check_service, check_jwt):
        try:
            part()
        except Exception as exc:  # noqa: BLE001 - a part that breaks is one failed check
            check(f"{part.__name__} ran to its end", False, repr(exc))
    failed = 0
    for name, ok, detail in RESULTS:
        print(f"  {'OK  ' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))
        failed += not ok
    print(f"  {len(RESULTS) - failed}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
