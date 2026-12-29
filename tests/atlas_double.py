"""An Atlas the tests can hold in a dict: answers by path, the requests it received.

`FakeAtlas` is an `httpx.MockTransport`: give it to `AtlasClient` (or `build_server`) as
``transport`` and no request leaves the process. A route answers a JSON document, a status
with an Atlas error code, raw bytes, or anything a callable returns; an unknown path
answers 404 ATLAS-404-00-005, as Atlas does for an unknown GUID. The documents below are
shaped as Atlas 2.1 and 2.4 answer them.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional, Union

import httpx

Answer = Union[httpx.Response, dict, list, tuple, Callable[[httpx.Request], Any]]

TABLE_GUID = "8f1c5d0e-2a4b-4c6d-9e8f-0a1b2c3d4e5f"
COLUMN_GUID = "c01c01c0-0000-4000-8000-000000000001"
COLUMN2_GUID = "c01c01c0-0000-4000-8000-000000000002"
DB_GUID = "db0db0db-0000-4000-8000-000000000001"
PROCESS_GUID = "9a9a9a9a-0000-4000-8000-000000000001"
SOURCE_GUID = "5c5c5c5c-0000-4000-8000-000000000001"
GLOSSARY_GUID = "61055a41-0000-4000-8000-000000000001"
TERM_GUID = "7e7e7e7e-0000-4000-8000-000000000001"
RELATIONSHIP_GUID = "4e1a4e1a-0000-4000-8000-000000000001"


def error(status: int, code: str, message: str = "") -> httpx.Response:
    """An Atlas error answer: ``errorCode`` and ``errorMessage``, as Atlas writes them."""
    return httpx.Response(status, json={"errorCode": code, "errorMessage": message or code})


def paged(items: list) -> Callable[[httpx.Request], httpx.Response]:
    """A route that pages ``items`` as Atlas does, by ``limit`` and ``offset``."""

    def answer(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params.get("offset", 0))
        limit = int(request.url.params.get("limit", len(items)))
        return httpx.Response(200, json=items[offset : offset + limit])

    return answer


def selected(names: list, rows: list, hidden: tuple = ()) -> Callable[[httpx.Request], dict]:
    """The DSL route of a ``select``: ``rows`` with the GUID (``g0``, ``g1``...) the server asks
    as their last column, then the headers of these GUIDs, those of ``hidden`` as Atlas hides
    them."""

    def answer(request: httpx.Request) -> dict:
        query = request.url.params["query"]
        if "__guid =" not in query:
            values = [[*r, f"g{i}"] if isinstance(r, list) else r for i, r in enumerate(rows)]
            return {"attributes": {"name": [*names, "__guid"], "values": values}}
        asked = [f"g{i}" for i in range(len(rows)) if f'"g{i}"' in query]
        return {"entities": [{"guid": "-1" if g in hidden else g} for g in asked]}

    return answer


def glossary_entity(guid: str, **attributes: Any) -> dict:
    """``GET /v2/entity/guid/{g}`` of a glossary, without its relations."""
    return {
        "entity": {
            "typeName": "AtlasGlossary",
            "guid": guid,
            "status": "ACTIVE",
            "attributes": {"qualifiedName": attributes.get("name", ""), **attributes},
        },
        "referredEntities": {},
    }


class FakeAtlas(httpx.MockTransport):
    """Answers by path (without ``/api/atlas``, as the client's paths read); records each
    request it receives in ``requests``."""

    def __init__(self, routes: Optional[dict[str, Answer]] = None) -> None:
        """Serve ``routes``, on top of `default_routes`."""
        self.routes: dict[str, Answer] = {**default_routes(), **(routes or {})}
        self.requests: list[httpx.Request] = []
        super().__init__(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        answer = self._answer(request)
        # As the network does: a body not read yet, that the client streams.
        return httpx.Response(
            answer.status_code,
            headers=answer.headers,
            stream=httpx.ByteStream(answer.content),
            request=request,
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.startswith("/api/atlas"):
            path = path[len("/api/atlas") :]
        answer = self.routes.get(path)
        if answer is None:
            return error(404, "ATLAS-404-00-005", f"Given instance guid {path} is invalid")
        if callable(answer) and not isinstance(answer, httpx.Response):
            answer = answer(request)
        if isinstance(answer, httpx.Response):
            return answer
        if isinstance(answer, tuple):
            status, body = answer
            if isinstance(body, bytes):
                return httpx.Response(status, content=body)
            return httpx.Response(status, json=body)
        return httpx.Response(200, json=answer)

    def last(self) -> httpx.Request:
        """The last request received."""
        return self.requests[-1]

    def paths(self) -> list[str]:
        """The paths received, in order."""
        return [r.url.path for r in self.requests]


def header(guid: str, type_name: str, qualified_name: str, name: str, **extra: Any) -> dict:
    """An entity header, as search and lineage answer them."""
    return {
        "typeName": type_name,
        "guid": guid,
        "status": "ACTIVE",
        "displayText": name,
        "attributes": {"qualifiedName": qualified_name, "name": name, **extra},
        "classificationNames": [],
        "meaningNames": [],
        "labels": [],
    }


def table_entity() -> dict:
    """``GET /v2/entity/guid/{g}`` of a Hive table, with its columns referred."""
    return {
        "referredEntities": {
            COLUMN_GUID: {
                "typeName": "hive_column",
                "guid": COLUMN_GUID,
                "status": "ACTIVE",
                "attributes": {
                    "name": "customer_id",
                    "qualifiedName": "sales.orders.customer_id@cm",
                    "type": "bigint",
                    "comment": "The customer",
                    "position": 0,
                },
                "classifications": [{"typeName": "PII", "entityGuid": COLUMN_GUID}],
                "meanings": [{"termGuid": TERM_GUID, "displayText": "Customer"}],
            },
            COLUMN2_GUID: {
                "typeName": "hive_column",
                "guid": COLUMN2_GUID,
                "status": "ACTIVE",
                "attributes": {
                    "name": "amount",
                    "qualifiedName": "sales.orders.amount@cm",
                    "type": "decimal(10,2)",
                    "position": 1,
                },
            },
        },
        "entity": {
            "typeName": "hive_table",
            "guid": TABLE_GUID,
            "status": "ACTIVE",
            "createdBy": "hive",
            "updatedBy": "admin",
            "createTime": 1700000000000,
            "updateTime": 1700000100000,
            "version": 3,
            "attributes": {
                "qualifiedName": "sales.orders@cm",
                "name": "orders",
                "description": "Orders of the shop",
                "owner": "etl",
                "tableType": "MANAGED_TABLE",
                "temporary": False,
                "parameters": {"transactional": "true"},
            },
            "relationshipAttributes": {
                "db": {
                    "guid": DB_GUID,
                    "typeName": "hive_db",
                    "displayText": "sales",
                    "relationshipStatus": "ACTIVE",
                },
                "columns": [
                    {
                        "guid": COLUMN_GUID,
                        "typeName": "hive_column",
                        "displayText": "customer_id",
                        "relationshipStatus": "ACTIVE",
                    },
                    {
                        "guid": COLUMN2_GUID,
                        "typeName": "hive_column",
                        "displayText": "amount",
                        "relationshipStatus": "ACTIVE",
                    },
                ],
            },
            "classifications": [
                {
                    "typeName": "PII",
                    "entityGuid": TABLE_GUID,
                    "entityStatus": "ACTIVE",
                    "attributes": {"level": "high"},
                }
            ],
            "meanings": [{"termGuid": TERM_GUID, "displayText": "Customer"}],
            "labels": ["gold"],
        },
    }


def default_routes() -> dict[str, Answer]:
    """A small catalogue: one database, one table of two columns, a process between a source
    and the table, one glossary of one term, one relationship."""
    entity = table_entity()
    return {
        "/admin/version": {"Version": "2.1.0", "Name": "apache-atlas"},
        "/admin/status": {"Status": "ACTIVE"},
        "/v2/search/basic": {
            "queryType": "BASIC",
            "approximateCount": 1,
            "entities": [header(TABLE_GUID, "hive_table", "sales.orders@cm", "orders")],
        },
        "/v2/search/dsl": {
            "queryType": "DSL",
            "entities": [header(TABLE_GUID, "hive_table", "sales.orders@cm", "orders")],
        },
        f"/v2/entity/guid/{TABLE_GUID}": entity,
        "/v2/entity/uniqueAttribute/type/hive_table": entity,
        f"/v2/entity/guid/{TABLE_GUID}/classifications": {
            "list": entity["entity"]["classifications"]
            + [{"typeName": "Sensitive", "entityGuid": DB_GUID, "attributes": {}}],
            "totalCount": 2,
        },
        f"/v2/entity/{TABLE_GUID}/audit": [
            {
                "entityId": TABLE_GUID,
                "timestamp": 1700000100000,
                "user": "admin",
                "action": "CLASSIFICATION_ADD",
                "details": "Added classification: PII",
            },
            {
                "entityId": TABLE_GUID,
                "timestamp": 1700000000000,
                "user": "hive",
                "action": "ENTITY_CREATE",
                "details": "Created",
            },
        ],
        f"/v2/lineage/{TABLE_GUID}": {
            "baseEntityGuid": TABLE_GUID,
            "lineageDirection": "BOTH",
            "lineageDepth": 3,
            "guidEntityMap": {
                SOURCE_GUID: header(SOURCE_GUID, "hive_table", "raw.orders@cm", "orders"),
                PROCESS_GUID: header(
                    PROCESS_GUID, "hive_process", "sales.orders@cm:1700000000000", "insert"
                ),
                TABLE_GUID: header(TABLE_GUID, "hive_table", "sales.orders@cm", "orders"),
            },
            "relations": [
                {"fromEntityId": SOURCE_GUID, "toEntityId": PROCESS_GUID, "relationshipId": "r1"},
                {"fromEntityId": PROCESS_GUID, "toEntityId": TABLE_GUID, "relationshipId": "r2"},
            ],
        },
        "/v2/glossary": [
            {
                "guid": GLOSSARY_GUID,
                "qualifiedName": "Business",
                "name": "Business",
                "shortDescription": "The business terms",
                "terms": [{"termGuid": TERM_GUID, "displayText": "Customer"}],
            }
        ],
        f"/v2/entity/guid/{GLOSSARY_GUID}": glossary_entity(
            GLOSSARY_GUID, name="Business", shortDescription="The business terms"
        ),
        f"/v2/glossary/{GLOSSARY_GUID}/terms/headers": paged(
            [{"termGuid": TERM_GUID, "displayText": "Customer", "relationGuid": "r-t"}]
        ),
        f"/v2/glossary/{GLOSSARY_GUID}/categories/headers": paged(
            [{"categoryGuid": "cat-1", "displayText": "Sales", "relationGuid": "r-c"}]
        ),
        f"/v2/glossary/{GLOSSARY_GUID}": {
            "guid": GLOSSARY_GUID,
            "qualifiedName": "Business",
            "name": "Business",
            "shortDescription": "The business terms",
            "terms": [{"termGuid": TERM_GUID, "displayText": "Customer"}],
            "categories": [{"categoryGuid": "cat-1", "displayText": "Sales"}],
        },
        f"/v2/glossary/term/{TERM_GUID}": {
            "guid": TERM_GUID,
            "qualifiedName": "Customer@Business",
            "name": "Customer",
            "shortDescription": "Who buys",
            "longDescription": "A person or a company that buys from the shop.",
            "abbreviation": "CUST",
            "examples": ["ACME"],
            "anchor": {"glossaryGuid": GLOSSARY_GUID, "displayText": "Business"},
            "synonyms": [{"termGuid": "t-2", "displayText": "Client"}],
            "categories": [{"categoryGuid": "cat-1", "displayText": "Sales"}],
            "assignedEntities": [
                {"guid": TABLE_GUID, "typeName": "hive_table", "displayText": "orders"}
            ],
        },
        "/v2/types/typedefs/headers": [
            {"guid": "t1", "name": "hive_table", "category": "ENTITY"},
            {"guid": "t2", "name": "hive_column", "category": "ENTITY"},
            {"guid": "t3", "name": "kafka_topic", "category": "ENTITY"},
        ],
        "/v2/types/typedef/name/hive_table": {
            "category": "ENTITY",
            "name": "hive_table",
            "description": "A Hive table",
            "serviceType": "hive",
            "typeVersion": "1.1",
            "superTypes": ["DataSet"],
            "subTypes": [],
            "attributeDefs": [
                {
                    "name": "tableType",
                    "typeName": "string",
                    "cardinality": "SINGLE",
                    "isOptional": True,
                    "isUnique": False,
                    "isIndexable": False,
                    "valuesMinCount": 0,
                }
            ],
        },
        f"/v2/relationship/guid/{RELATIONSHIP_GUID}": {
            "relationship": {
                "guid": RELATIONSHIP_GUID,
                "typeName": "hive_table_columns",
                "status": "ACTIVE",
                "label": "__hive_table.columns",
                "end1": {"guid": TABLE_GUID, "typeName": "hive_table"},
                "end2": {"guid": COLUMN_GUID, "typeName": "hive_column"},
                "attributes": {"description": "", "owner": None},
            }
        },
    }


def body(response: httpx.Response) -> Any:
    """The JSON a response carries."""
    return json.loads(response.content)
